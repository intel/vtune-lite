//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

// Windows only: collector injection and child process following.
//
//   InjectCollector()          loads the collector DLL into a suspended process
//                              and waits for its initialization; used by the
//                              launcher (vtune_lite.exe) and by the hook below.
//   ChildFollower::Install()   called by the collector in every profiled
//                              process. Hooks CreateProcessInternalW, the
//                              function CreateProcess{A,W}, CreateProcessAsUser*
//                              and CreateProcessWithLogonW end up in, so every
//                              child is created suspended, gets the collector
//                              injected, and is then resumed.
//
// Linux gets the same behavior for free from the inherited LD_PRELOAD.

#ifndef VTUNE_LITE_UTILS_WIN_CHILD_FOLLOW_H_
#define VTUNE_LITE_UTILS_WIN_CHILD_FOLLOW_H_

#ifndef _WIN32
#error "win_child_follow.h is for Windows only"
#endif

#include <windows.h>
#include <tlhelp32.h>

#include <atomic>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

#include "utils/child_follow.h"
#include "utils/utils.h"

namespace utils {
namespace childfollow {

// Inject |lib_path| into |process| (created suspended) and wait for the
// collector to signal the event |init_done_name| (the collector opens it by
// name once Init() is done). The main thread of the process is not touched.
// Returns false and fills |error| if injection failed. The collector installs
// the CreateProcess hook inside Init(), before it signals the event, so the
// caller must not resume the process until this returns true. A timeout is
// therefore a failure, with |*init_pending| set (the collector may still be
// initializing in the process, which must then not run).
inline bool InjectCollector(HANDLE process, const std::string& lib_path,
                            const std::string& init_done_name, std::string& error,
                            bool* init_pending = nullptr) {
  HANDLE init_done = CreateEventA(nullptr, TRUE, FALSE, init_done_name.c_str());
  if (init_done == nullptr) {
    error = "Failed to create initialization event: " + std::to_string(GetLastError());
    return false;
  }

  bool ok = false;
  do {
    void* pathname = VirtualAllocEx(process, nullptr, lib_path.size() + 1, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (pathname == nullptr) {
      error = "Failed to allocate memory: " + std::to_string(GetLastError());
      break;
    }
    if (!WriteProcessMemory(process, pathname, lib_path.c_str(), lib_path.size() + 1, nullptr)) {
      error = "Failed to write target process memory: " + std::to_string(GetLastError());
      break;
    }
    LPTHREAD_START_ROUTINE loadlibrary = reinterpret_cast<LPTHREAD_START_ROUTINE>(
        GetProcAddress(GetModuleHandleA("kernel32.dll"), "LoadLibraryA"));
    if (loadlibrary == nullptr) {
      error = "Failed to get address of LoadLibraryA: " + std::to_string(GetLastError());
      break;
    }
    HANDLE thr = CreateRemoteThread(process, nullptr, 0, loadlibrary, pathname, 0, nullptr);
    if (thr == nullptr) {
      error = "Failed to create thread for initialization: " + std::to_string(GetLastError());
      break;
    }
    // Bounded like the init-done wait below; the loader thread may still be
    // running in the process after a timeout.
    constexpr DWORD kLoaderTimeoutMs = 120000;
    if (WaitForSingleObject(thr, kLoaderTimeoutMs) != WAIT_OBJECT_0) {
      error = "Failed to wait for thread to complete the initialization: " + std::to_string(GetLastError());
      if (init_pending != nullptr) *init_pending = true;
      CloseHandle(thr);
      break;
    }
    DWORD ret = 0;
    GetExitCodeThread(thr, &ret);
    CloseHandle(thr);
    if (ret == 0) {
      error = "Initialization thread failed";
      break;
    }

    // Bounded so a stuck driver gives a warning instead of a silent hang.
    constexpr DWORD kInitTimeoutMs = 120000;
    if (WaitForSingleObject(init_done, kInitTimeoutMs) != WAIT_OBJECT_0) {
      error = "Timed out waiting for vtune-lite initialization to complete";
      if (init_pending != nullptr) *init_pending = true;
      break;
    }
    ok = true;
  } while (0);

  CloseHandle(init_done);
  return ok;
}

// True if this process was started by an application under profiling, not by
// the vtune-lite launcher itself (i.e. it is a followed child). False if the
// parent cannot be determined.
inline bool IsFollowedChild() {
  static const bool result = [] {
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap == INVALID_HANDLE_VALUE) return false;
    PROCESSENTRY32W e = {};
    e.dwSize = sizeof(e);
    DWORD self = GetCurrentProcessId();
    DWORD parent = 0;
    std::vector<PROCESSENTRY32W> all;
    for (BOOL ok = Process32FirstW(snap, &e); ok; ok = Process32NextW(snap, &e)) {
      if (e.th32ProcessID == self) parent = e.th32ParentProcessID;
      all.push_back(e);
    }
    CloseHandle(snap);
    for (const auto& p : all) {
      if (p.th32ProcessID == parent && parent != 0) {
        std::wstring name(p.szExeFile);
        return !IsToolLauncher<wchar_t>(name.c_str(), nullptr);
      }
    }
    return false;
  }();
  return result;
}

class ChildFollower {
 public:
  // Hook child creation in this process. |lib_path| is the full path of the
  // collector DLL to inject into children, |init_done_prefix| the prefix of the
  // initialization event (the child's PID is appended).
  // Returns false (and prints a warning) if the hook could not be installed;
  // the process then simply does not follow its children.
  static bool Install(const std::string& lib_path, const std::string& init_done_prefix) {
#if defined(_M_X64) || defined(__x86_64__)
    if (installed_) return true;
    lib_path_ = lib_path;
    init_done_prefix_ = init_done_prefix;

    HMODULE mod = GetModuleHandleW(L"kernelbase.dll");
    FARPROC target = mod ? GetProcAddress(mod, "CreateProcessInternalW") : nullptr;
    if (target == nullptr) {
      mod = GetModuleHandleW(L"kernel32.dll");
      target = mod ? GetProcAddress(mod, "CreateProcessInternalW") : nullptr;
    }
    if (target == nullptr) {
      return Fail("CreateProcessInternalW not found");
    }

    uint8_t* code = reinterpret_cast<uint8_t*>(target);
    constexpr size_t kMaxPrologue = 32;
    size_t len = PrologueLength(code, kMaxPrologue, kRelJumpSize);
    if (len == 0) {
      return Fail("unsupported function prologue");
    }

    // Stub: [absolute jump to the hook][copied prologue][absolute jump back].
    // It is allocated within +-2GB of the target so a 5 byte jump reaches it.
    constexpr size_t kStubSize = 128;
    uint8_t* stub = AllocateNear(code, kStubSize);
    if (stub == nullptr) {
      return Fail("no memory near the target function");
    }
    WriteAbsJump(stub, reinterpret_cast<uint64_t>(&HookedCreateProcessInternalW));
    uint8_t* trampoline = stub + 16;
    memcpy(trampoline, code, len);
    WriteAbsJump(trampoline + len, reinterpret_cast<uint64_t>(code + len));

    uint8_t patch[kMaxPrologue];
    memset(patch, 0x90, sizeof(patch));
    if (!WriteRelJump(patch, reinterpret_cast<uint64_t>(code), reinterpret_cast<uint64_t>(stub))) {
      VirtualFree(stub, 0, MEM_RELEASE);
      return Fail("stub out of range");
    }

    original_ = reinterpret_cast<CreateProcessInternalW_t>(trampoline);

    DWORD old_protect = 0;
    if (!VirtualProtect(code, len, PAGE_EXECUTE_READWRITE, &old_protect)) {
      VirtualFree(stub, 0, MEM_RELEASE);
      original_ = nullptr;
      return Fail("VirtualProtect failed: " + std::to_string(GetLastError()));
    }
    memcpy(code, patch, len);
    VirtualProtect(code, len, old_protect, &old_protect);
    FlushInstructionCache(GetCurrentProcess(), code, len);
    installed_ = true;
    return true;
#else
    (void)lib_path; (void)init_done_prefix;
    return Fail("only x64 is supported");
#endif
  }

 private:
  using CreateProcessInternalW_t = BOOL(WINAPI*)(HANDLE, LPCWSTR, LPWSTR, LPSECURITY_ATTRIBUTES,
                                                  LPSECURITY_ATTRIBUTES, BOOL, DWORD, LPVOID, LPCWSTR,
                                                  LPSTARTUPINFOW, LPPROCESS_INFORMATION, PHANDLE);

  // True if this process is the vtune-lite launcher (it runs under an outer one).
  static bool IsLauncherProcess() {
    static const bool result = [] {
      wchar_t path[MAX_PATH * 2];
      DWORD n = GetModuleFileNameW(nullptr, path, static_cast<DWORD>(sizeof(path) / sizeof(path[0])));
      return n > 0 && n < sizeof(path) / sizeof(path[0]) && IsToolLauncher<wchar_t>(path, nullptr);
    }();
    return result;
  }

  static bool Fail(const std::string& why) {
    std::cerr << "[WARNING] Child processes will not be followed: " << why << std::endl;
    return false;
  }

  // Allocate executable memory within +-1.5GB of |addr|.
  static uint8_t* AllocateNear(const void* addr, size_t size) {
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    const uint64_t gran = si.dwAllocationGranularity;
    const uint64_t base = reinterpret_cast<uint64_t>(addr);
    const uint64_t range = 0x60000000ULL;
    const uint64_t lo = base > range ? base - range : 0;
    const uint64_t hi = base + range;
    for (uint64_t a = (base & ~(gran - 1)); a > lo && a > gran; a -= gran) {
      void* p = VirtualAlloc(reinterpret_cast<void*>(a), size, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
      if (p != nullptr) return static_cast<uint8_t*>(p);
    }
    for (uint64_t a = (base & ~(gran - 1)) + gran; a < hi; a += gran) {
      void* p = VirtualAlloc(reinterpret_cast<void*>(a), size, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
      if (p != nullptr) return static_cast<uint8_t*>(p);
    }
    return nullptr;
  }

  // "NAME=value" entries of the current environment that the child's
  // collector needs; added to an explicit environment block.
  template <typename CharT>
  static std::vector<std::basic_string<CharT>> ToolVariables(CharT* strings) {
    std::vector<std::basic_string<CharT>> vars;
    static const char* prefixes[] = {
        "VTUNE_LITE_", "INTEL_LIBITTNOTIFY64=",
        // runtime switches set by the launcher (SetProfilingEnvironment & co.)
        "ZE_ENABLE_TRACING_LAYER=", "ZET_ENABLE_METRICS=", "ZES_ENABLE_SYSMAN=",
        "UR_ENABLE_LAYERS=", "XPTI_", "CCL_ITT_LEVEL="};
    for (CharT* p = strings; p != nullptr && *p != 0;) {
      std::basic_string<CharT> e(p);
      p += e.size() + 1;
      for (const char* prefix : prefixes) {
        size_t n = strlen(prefix);
        bool match = e.size() >= n;
        for (size_t i = 0; match && i < n; ++i) {
          match = (detail::Lower(e[i]) == detail::Lower(static_cast<CharT>(prefix[i])));
        }
        if (match) {
          vars.push_back(e);
          break;
        }
      }
    }
    return vars;
  }

  static BOOL WINAPI HookedCreateProcessInternalW(HANDLE token, LPCWSTR app, LPWSTR cmd,
      LPSECURITY_ATTRIBUTES pattr, LPSECURITY_ATTRIBUTES tattr, BOOL inherit, DWORD flags,
      LPVOID env, LPCWSTR cwd, LPSTARTUPINFOW si, LPPROCESS_INFORMATION pi, PHANDLE new_token) {
    ChildCreation creation = ChildCreationFlags(flags);
    // A launcher profiled by an outer launcher (vtune-lite vtune-lite app) injects
    // its application itself, with its own init-done wait. Injecting here as well
    // would load the collector twice: the launcher's LoadLibrary then does not
    // start a second initialization and its wait never ends.
    const bool in_launcher = IsLauncherProcess();
    // An impersonating thread: the init-done event would get its DACL from the
    // impersonation token and the child could not signal it.
    bool impersonating = false;
    {
      HANDLE thread_token = nullptr;
      if (OpenThreadToken(GetCurrentThread(), TOKEN_QUERY, TRUE, &thread_token)) {
        CloseHandle(thread_token);
        impersonating = true;
        static std::atomic<bool> warned{false};
        if (!warned.exchange(true)) {
          std::cerr << "[WARNING] A thread that impersonates a user creates a process: it and its children are not followed." << std::endl;
        }
      }
    }
    // A token means CreateProcessAsUser/WithToken: the child may live in another
    // session, where the init-done event of this one is not visible.
    if (token != nullptr || impersonating || in_launcher || IsToolLauncher<wchar_t>(app, cmd)) {
      // e.g. a test app running "vtune-lite --resume <session>": leave it alone.
      creation.flags = flags;
      creation.resume_after_inject = false;
      creation.inject = false;
    }

    // An explicit environment block does not inherit the tool's variables. Only a
    // child that is going to be injected gets them; the others (debuggee, token,
    // impersonation, launcher) get the caller's block untouched.
    std::vector<wchar_t> wenv;
    std::vector<char> aenv;
    LPVOID use_env = env;
    if (env != nullptr && creation.inject) {
      if (flags & kCreateUnicodeEnvironment) {
        LPWCH cur = GetEnvironmentStringsW();
        wenv = MergeEnvironment<wchar_t>(static_cast<const wchar_t*>(env), ToolVariables<wchar_t>(cur));
        if (cur) FreeEnvironmentStringsW(cur);
        use_env = wenv.data();
      } else {
        LPCH cur = GetEnvironmentStringsA();
        aenv = MergeEnvironment<char>(static_cast<const char*>(env), ToolVariables<char>(cur));
        if (cur) FreeEnvironmentStringsA(cur);
        use_env = aenv.data();
      }
    }

    PROCESS_INFORMATION local = {};
    LPPROCESS_INFORMATION out = pi != nullptr ? pi : &local;
    BOOL ok = original_(token, app, cmd, pattr, tattr, inherit, creation.flags, use_env, cwd, si, out, new_token);
    if (!ok) {
      return FALSE;
    }

    // The image the system resolved (an unquoted command line with spaces can
    // name the launcher only after probing several candidates).
    bool is_launcher = false;
    if (creation.inject) {
      wchar_t image[MAX_PATH * 2];
      DWORD image_len = static_cast<DWORD>(sizeof(image) / sizeof(image[0]));
      is_launcher = QueryFullProcessImageNameW(out->hProcess, 0, image, &image_len) &&
                    IsToolLauncher<wchar_t>(image, nullptr);
    }

    BOOL wow64 = FALSE;
    if (!creation.inject || is_launcher) {
      // debugged child or the vtune-lite launcher: left alone
    } else if (IsWow64Process(out->hProcess, &wow64) && wow64) {
      std::cerr << "[WARNING] Not following 32-bit child process " << out->dwProcessId << std::endl;
    } else {
      std::string error;
      bool init_pending = false;
      const std::string event_name = init_done_prefix_ + std::to_string(out->dwProcessId);
      if (!InjectCollector(out->hProcess, lib_path_, event_name, error, &init_pending)) {
        std::cerr << "[WARNING] Failed to follow child process " << out->dwProcessId << ": " << error << std::endl;
        if (init_pending) {
          // The collector may still be installing its hook in the child; running
          // it now would race with that. Do not leave a half-initialized child.
          TerminateProcess(out->hProcess, 1);
          CloseHandle(out->hThread);
          CloseHandle(out->hProcess);
          SetLastError(ERROR_TIMEOUT);
          return FALSE;
        }
      }
    }

    if (!is_launcher && !in_launcher && !impersonating) {
      // Leave a marker the launcher can see (see ChildMarkerName()).
      const std::string data_dir = utils::GetEnv("VTUNE_LITE_DataDir");
      if (!data_dir.empty()) {
        std::ofstream(data_dir + "\\" + ChildMarkerName(out->dwProcessId)).put('\n');
      }
    }

    if (creation.resume_after_inject) {
      ResumeThread(out->hThread);
    }
    if (pi == nullptr) {
      CloseHandle(local.hThread);
      CloseHandle(local.hProcess);
    }
    return TRUE;
  }

  static inline bool installed_ = false;
  static inline std::string lib_path_;
  static inline std::string init_done_prefix_;
  static inline CreateProcessInternalW_t original_ = nullptr;
};

}  // namespace childfollow
}  // namespace utils

#endif /* VTUNE_LITE_UTILS_WIN_CHILD_FOLLOW_H_ */
