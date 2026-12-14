//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

// Platform independent helpers for following child processes on Windows.
// They operate on plain bytes and strings so they can be unit tested on any
// platform; the Windows-only glue is in utils/win_child_follow.h.
//
//   - PrologueLength():  how many whole instructions of a function prologue
//                        can be copied to a trampoline unchanged;
//   - Write*Jump():      encode the jumps used by the inline hook;
//   - MergeEnvironment(): append the tool's variables to an environment block
//                        the application passes explicitly to CreateProcess;
//   - ChildCreationFlags(): force CREATE_SUSPENDED so the collector can be
//                        injected before the child runs.

#ifndef VTUNE_LITE_UTILS_CHILD_FOLLOW_H_
#define VTUNE_LITE_UTILS_CHILD_FOLLOW_H_

#include <stdint.h>
#include <string.h>

#include <string>
#include <vector>

namespace utils {
namespace childfollow {

// Values from winbase.h, repeated so this header builds everywhere.
constexpr uint32_t kCreateSuspended = 0x00000004;
constexpr uint32_t kCreateUnicodeEnvironment = 0x00000400;
constexpr uint32_t kDebugProcess = 0x00000001;
constexpr uint32_t kDebugOnlyThisProcess = 0x00000002;

constexpr size_t kRelJumpSize = 5;    // E9 rel32
constexpr size_t kAbsJumpSize = 14;   // FF 25 00000000 <abs64>

struct ChildCreation {
  uint32_t flags;           // flags to pass to the real CreateProcess
  bool resume_after_inject; // the caller did not ask for a suspended child
  bool inject;              // inject the collector into the child
};

inline ChildCreation ChildCreationFlags(uint32_t caller_flags) {
  ChildCreation c;
  // Injecting synchronously from the thread that creates a debuggee would
  // deadlock: that thread has to service the child's startup debug events.
  if (caller_flags & (kDebugProcess | kDebugOnlyThisProcess)) {
    c.flags = caller_flags;
    c.resume_after_inject = false;
    c.inject = false;
    return c;
  }
  c.inject = true;
  c.resume_after_inject = (caller_flags & kCreateSuspended) == 0;
  c.flags = caller_flags | kCreateSuspended;
  return c;
}

namespace detail {
template <typename CharT>
inline CharT Lower(CharT c) {
  return (c >= static_cast<CharT>('A') && c <= static_cast<CharT>('Z')) ? static_cast<CharT>(c - 'A' + 'a') : c;
}
}  // namespace detail

// True if the program being started (|app|, or else the first token of
// |cmdline|) is the vtune-lite launcher itself, e.g. an application that runs
// "vtune-lite --resume <session>". Such control commands must not get a
// collector injected: its teardown would release the session's shared state.
template <typename CharT>
bool IsToolLauncher(const CharT* app, const CharT* cmdline) {
  std::basic_string<CharT> path;
  const CharT* p = (app != nullptr && *app != 0) ? app : cmdline;
  if (p == nullptr) return false;
  if (*p == static_cast<CharT>('"')) {
    ++p;
    while (*p != 0 && *p != static_cast<CharT>('"')) path.push_back(*p++);
  } else if (p == app) {
    while (*p != 0) path.push_back(*p++);
  } else {
    while (*p != 0 && *p != static_cast<CharT>(' ') && *p != static_cast<CharT>('\t')) path.push_back(*p++);
  }
  size_t slash = path.find_last_of(std::basic_string<CharT>({static_cast<CharT>('\\'), static_cast<CharT>('/')}));
  // Compared in CharT: narrowing wide characters would let a non-ASCII name whose
  // low byte is ASCII (U+0176 -> 'v') pass for the launcher.
  std::basic_string<CharT> name;
  for (size_t i = (slash == std::basic_string<CharT>::npos ? 0 : slash + 1); i < path.size(); ++i) {
    name.push_back(detail::Lower(path[i]));
  }
  auto equals = [&name](const char* lit) {
    size_t n = strlen(lit);
    if (name.size() != n) return false;
    for (size_t i = 0; i < n; ++i) {
      if (name[i] != static_cast<CharT>(lit[i])) return false;
    }
    return true;
  };
  return equals("vtune-lite.exe") || equals("vtune-lite");
}

// |path| made absolute against |cwd| without touching the file system. Portable
// reference used by the unit tests; the Windows launcher uses GetFullPathNameA,
// which also understands multi-byte code pages (a DBCS trail byte 0x5C is not a
// separator). A
// followed child may start in another directory (CreateProcess lpCurrentDirectory
// or a chdir), where a relative output path would name a different file.
// Absolute paths (drive, root-relative, UNC) and empty strings are unchanged.
inline std::string AbsolutizePath(const std::string& path, const std::string& cwd) {
  if (path.empty() || cwd.empty()) return path;
  auto is_sep = [](char c) { return c == '/' || c == '\\'; };
  auto is_letter = [](char c) { return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z'); };
  const bool cwd_drive = cwd.size() >= 2 && cwd[1] == ':' && is_letter(cwd[0]);
  const bool drive = path.size() >= 2 && path[1] == ':' && is_letter(path[0]);
  if (drive && path.size() >= 3 && is_sep(path[2])) return path;      // C:\dir
  if (drive) {                                                        // C:dir
    // relative to the current directory of that drive: only known for ours
    const bool same = cwd_drive && (cwd[0] | 0x20) == (path[0] | 0x20);
    if (!same) return path;
    return path.size() == 2 ? cwd : AbsolutizePath(path.substr(2), cwd);   // bare "C:" is the directory itself
  }
  if (is_sep(path[0])) {
    if (path.size() >= 2 && is_sep(path[1])) return path;             // UNC
    return cwd_drive ? cwd.substr(0, 2) + path : path;                // \dir: current drive
  }
  return is_sep(cwd[cwd.size() - 1]) ? cwd + path : cwd + "\\" + path;
}

// Encode "jmp [rip+0]; .quad target" (14 bytes).
inline void WriteAbsJump(uint8_t* out, uint64_t target) {
  out[0] = 0xFF;
  out[1] = 0x25;
  out[2] = out[3] = out[4] = out[5] = 0;
  memcpy(out + 6, &target, sizeof(target));
}

// Encode "jmp rel32" from the instruction at |from| to |to|.
// Returns false if |to| is out of the +-2GB range.
inline bool WriteRelJump(uint8_t* out, uint64_t from, uint64_t to) {
  int64_t delta = static_cast<int64_t>(to) - static_cast<int64_t>(from + kRelJumpSize);
  if (delta > INT32_MAX || delta < INT32_MIN) {
    return false;
  }
  int32_t rel = static_cast<int32_t>(delta);
  out[0] = 0xE9;
  memcpy(out + 1, &rel, sizeof(rel));
  return true;
}

// Length of one x86-64 instruction that is position independent (so it can be
// copied to another address as is), or 0 if it is not recognized or uses
// RIP-relative addressing / relative branches / returns.
// Only the forms found in the prologues of system DLL functions are handled;
// anything else makes the hook decline to install (children are then not
// followed, with a warning) rather than risk corrupting code.
inline size_t PositionIndependentInsnLength(const uint8_t* p, size_t avail) {
  size_t i = 0;
  auto need = [&](size_t n) { return i + n <= avail; };

  bool opsize16 = false;
  if (need(1) && p[i] == 0x66) { opsize16 = true; ++i; }
  bool rex_w = false;
  if (need(1) && (p[i] & 0xF0) == 0x40) { rex_w = (p[i] & 0x08) != 0; ++i; }
  if (rex_w) opsize16 = false;  // REX.W overrides the 0x66 operand-size prefix
  if (!need(1)) return 0;
  uint8_t op = p[i++];

  // ModRM (+SIB, +disp) length starting at p[i]; 0 if RIP-relative / truncated.
  auto modrm_len = [&]() -> size_t {
    if (!need(1)) return 0;
    uint8_t m = p[i];
    uint8_t mod = m >> 6, rm = m & 7;
    size_t len = 1;
    if (mod == 3) return len;
    if (rm == 4) {                       // SIB
      if (!need(len + 1)) return 0;
      uint8_t sib = p[i + len];
      ++len;
      if (mod == 0 && (sib & 7) == 5) len += 4;  // disp32, no base
    } else if (mod == 0 && rm == 5) {
      return 0;                          // RIP-relative
    }
    if (mod == 1) len += 1;
    else if (mod == 2) len += 4;
    return need(len) ? len : 0;
  };

  if ((op >= 0x50 && op <= 0x5F) || op == 0x90) {   // push/pop r, nop
    return i;
  }
  switch (op) {
    case 0x01: case 0x03: case 0x09: case 0x0B: case 0x21: case 0x23:
    case 0x29: case 0x2B: case 0x31: case 0x33: case 0x39: case 0x3B:
    case 0x85: case 0x84: case 0x88: case 0x89: case 0x8A: case 0x8B:
    case 0x8D: {                         // ALU / mov / lea r, r/m
      size_t m = modrm_len();
      return m ? i + m : 0;
    }
    case 0x83: case 0x80: {              // group1 r/m, imm8
      size_t m = modrm_len();
      return (m && need(m + 1)) ? i + m + 1 : 0;
    }
    case 0x81: {                         // group1 r/m, imm32 (imm16 with 66)
      size_t m = modrm_len();
      size_t imm = opsize16 ? 2 : 4;
      return (m && need(m + imm)) ? i + m + imm : 0;
    }
    case 0xC7: {                         // mov r/m, imm32 (/0 only; C7 F8 is XBEGIN)
      if (!need(1) || ((p[i] >> 3) & 7) != 0) return 0;
      size_t m = modrm_len();
      size_t imm = opsize16 ? 2 : 4;
      return (m && need(m + imm)) ? i + m + imm : 0;
    }
    case 0x0F: {
      if (!need(1)) return 0;
      uint8_t op2 = p[i++];
      if (op2 == 0x1F || op2 == 0xB6 || op2 == 0xB7 || op2 == 0xBE || op2 == 0xBF) {
        size_t m = modrm_len();       // multi-byte nop, movzx, movsx
        return m ? i + m : 0;
      }
      return 0;
    }
    default:
      break;
  }
  if (op >= 0xB8 && op <= 0xBF) {      // mov r, imm32 / imm64 (REX.W)
    size_t imm = rex_w ? 8 : (opsize16 ? 2 : 4);
    return need(imm) ? i + imm : 0;
  }
  return 0;
}

// Number of bytes (>= min_len, whole instructions) at |code| that can be moved
// to a trampoline unchanged; 0 if no such prefix of at most |avail| bytes.
inline size_t PrologueLength(const uint8_t* code, size_t avail, size_t min_len) {
  size_t total = 0;
  while (total < min_len) {
    size_t n = PositionIndependentInsnLength(code + total, avail - total);
    if (n == 0) return 0;
    total += n;
  }
  return total;
}

// |block| is a CreateProcess environment block: "NAME=value\0...\0\0".
// Returns a block with every entry of |extra| ("NAME=value") whose NAME is not
// already present (case-insensitive, as on Windows) appended. A null block
// means "inherit the parent's environment" and is returned as null by the
// caller; this function is only for explicit blocks.
template <typename CharT>
std::vector<CharT> MergeEnvironment(const CharT* block,
                                    const std::vector<std::basic_string<CharT>>& extra) {
  std::vector<CharT> out;
  std::vector<std::basic_string<CharT>> names;
  const CharT* p = block;
  while (p != nullptr && *p != 0) {
    size_t len = 0;
    while (p[len] != 0) ++len;
    out.insert(out.end(), p, p + len + 1);
    // A name starting with '=' (e.g. "=C:=C:\\dir") is kept whole up to the next '='.
    size_t start = (p[0] == static_cast<CharT>('=')) ? 1 : 0;
    size_t eq = start;
    while (eq < len && p[eq] != static_cast<CharT>('=')) ++eq;
    std::basic_string<CharT> name(p, eq);
    for (auto& c : name) c = detail::Lower(c);
    names.push_back(std::move(name));
    p += len + 1;
  }
  for (const auto& e : extra) {
    size_t eq = e.find(static_cast<CharT>('='));
    if (eq == std::basic_string<CharT>::npos || eq == 0) continue;
    std::basic_string<CharT> name = e.substr(0, eq);
    for (auto& c : name) c = detail::Lower(c);
    bool found = false;
    for (const auto& n : names) {
      if (n == name) { found = true; break; }
    }
    if (found) continue;
    names.push_back(name);
    out.insert(out.end(), e.begin(), e.end());
    out.push_back(0);
  }
  out.push_back(0);
  if (out.size() == 1) out.push_back(0);   // empty block is "\0\0"
  return out;
}

// The launcher's job cannot see every followed process (breakaway children and
// their descendants, or a failed job). The hook therefore leaves ".child.<pid>"
// in the data directory for every child it creates; the launcher keeps the
// directory while any such process is alive or cannot be queried.
inline std::string ChildMarkerName(uint32_t pid) {
  return ".child." + std::to_string(pid);
}

inline bool ParseChildMarkerPid(const std::string& filename, uint32_t& pid) {
  static const char kPrefix[] = ".child.";
  const size_t plen = sizeof(kPrefix) - 1;
  if (filename.size() <= plen || filename.compare(0, plen, kPrefix) != 0) return false;
  uint64_t value = 0;
  for (size_t i = plen; i < filename.size(); ++i) {
    if (filename[i] < '0' || filename[i] > '9') return false;
    value = value * 10 + static_cast<uint64_t>(filename[i] - '0');
    if (value > UINT32_MAX) return false;
  }
  pid = static_cast<uint32_t>(value);
  return true;
}

// If |filename| is "<prefix>metrics.<pid>.q" (".metrics." for the legacy
// layout) with a decimal pid, store the pid and return true. These are the
// per-process raw metric query files; the launcher post-processes the one of
// every process that ran, children included.
inline bool ParseMetricQueryFilePid(const std::string& filename, uint32_t& pid) {
  static const char* const kPrefixes[] = {".metrics.", "metrics."};
  static const char kSuffix[] = ".q";
  for (const char* prefix : kPrefixes) {
    const size_t plen = strlen(prefix);
    if (filename.size() <= plen + sizeof(kSuffix) - 1 || filename.compare(0, plen, prefix) != 0) {
      continue;
    }
    const size_t end = filename.size() - (sizeof(kSuffix) - 1);
    if (filename.compare(end, std::string::npos, kSuffix) != 0) {
      continue;
    }
    uint64_t value = 0;
    bool digits = end > plen;
    for (size_t i = plen; i < end && digits; ++i) {
      if (filename[i] < '0' || filename[i] > '9') {
        digits = false;
      } else {
        value = value * 10 + static_cast<uint64_t>(filename[i] - '0');
        if (value > UINT32_MAX) digits = false;
      }
    }
    if (digits) {
      pid = static_cast<uint32_t>(value);
      return true;
    }
  }
  return false;
}

}  // namespace childfollow
}  // namespace utils

#endif /* VTUNE_LITE_UTILS_CHILD_FOLLOW_H_ */
