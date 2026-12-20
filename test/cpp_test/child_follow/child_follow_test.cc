//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

// Unit tests for utils/child_follow.h, the platform independent part of
// following child processes on Windows. Real x86-64 prologues of system DLL
// functions are used as input, so the CreateProcess hook is checked without
// Windows.

#include <iostream>
#include <string>
#include <vector>

#include "utils/child_follow.h"

namespace cf = utils::childfollow;

namespace {

int failures = 0;

#define EXPECT(cond, msg)                                              \
  do {                                                                 \
    if (!(cond)) {                                                     \
      ++failures;                                                      \
      std::cerr << "[FAIL] " << __LINE__ << ": " << msg << std::endl;  \
    }                                                                  \
  } while (0)

void TestChildCreationFlags() {
  auto c = cf::ChildCreationFlags(0);
  EXPECT(c.flags == cf::kCreateSuspended && c.resume_after_inject, "flags 0 -> suspended, resume");
  c = cf::ChildCreationFlags(cf::kCreateSuspended | 0x10);
  EXPECT(c.flags == (cf::kCreateSuspended | 0x10) && !c.resume_after_inject,
         "caller's CREATE_SUSPENDED is kept and the child is not resumed");
  c = cf::ChildCreationFlags(cf::kCreateUnicodeEnvironment);
  EXPECT((c.flags & cf::kCreateUnicodeEnvironment) && c.resume_after_inject, "other flags preserved");
  // Debugged children are created as the caller asked and not injected.
  c = cf::ChildCreationFlags(cf::kDebugProcess | 0x10);
  EXPECT(c.flags == (cf::kDebugProcess | 0x10) && !c.inject && !c.resume_after_inject, "DEBUG_PROCESS: untouched");
  c = cf::ChildCreationFlags(cf::kDebugOnlyThisProcess);
  EXPECT(c.flags == cf::kDebugOnlyThisProcess && !c.inject, "DEBUG_ONLY_THIS_PROCESS: untouched");
  EXPECT(cf::ChildCreationFlags(0).inject, "normal child is injected");
}

void TestToolLauncher() {
  const wchar_t* none = nullptr;
  EXPECT(cf::IsToolLauncher<wchar_t>(L"C:\\x\\vtune-lite.exe", none), "app path");
  EXPECT(cf::IsToolLauncher<wchar_t>(none, L"\"C:\\Program Files\\vtune-lite.exe\" --resume test"), "quoted cmdline");
  EXPECT(cf::IsToolLauncher<wchar_t>(none, L"C:\\x\\VTUNE-LITE --pause s"), "unquoted, case, no extension");
  EXPECT(!cf::IsToolLauncher<wchar_t>(none, L"cmd.exe /c C:\\x\\vtune-lite.exe --resume t"), "cmd.exe is followed");
  EXPECT(!cf::IsToolLauncher<wchar_t>(L"C:\\x\\app.exe", L"vtune-lite.exe"), "app wins over cmdline");
  EXPECT(!cf::IsToolLauncher<wchar_t>(none, none), "null");
  EXPECT(!cf::IsToolLauncher<wchar_t>(L"C:\\x\\\x0176tune-lite.exe", none), "non-ASCII name is not the launcher");
  EXPECT(!cf::IsToolLauncher<char16_t>(u"C:\\x\\\u0176tune-lite", nullptr), "UTF-16 non-ASCII name");
}

void TestAbsolutizePath() {
  EXPECT(cf::AbsolutizePath("out\\r.txt", "C:\\work") == "C:\\work\\out\\r.txt", "relative");
  EXPECT(cf::AbsolutizePath("r.txt", "C:\\work\\") == "C:\\work\\r.txt", "no double separator");
  EXPECT(cf::AbsolutizePath("D:\\x\\r.txt", "C:\\work") == "D:\\x\\r.txt", "drive path unchanged");
  EXPECT(cf::AbsolutizePath("d:r", "C:\\work") == "d:r", "drive-relative on another drive left alone");
  EXPECT(cf::AbsolutizePath("C:", "C:\\work") == "C:\\work", "bare drive is the current directory");
  EXPECT(cf::AbsolutizePath("D:", "C:\\work") == "D:", "bare other drive left alone");
  EXPECT(cf::AbsolutizePath("c:r", "C:\\work") == "C:\\work\\r", "drive-relative on the current drive");
  EXPECT(cf::AbsolutizePath("\\out\\r", "C:\\work") == "C:\\out\\r", "root-relative gets the current drive");
  EXPECT(cf::AbsolutizePath("\\\\srv\\share\\r", "C:\\work") == "\\\\srv\\share\\r", "UNC unchanged");
  EXPECT(cf::AbsolutizePath("/tmp/r", "/home/u") == "/tmp/r", "rooted without drive unchanged");
  EXPECT(cf::AbsolutizePath("", "C:\\work").empty(), "empty unchanged");
}

void TestPrologue() {
  // mov [rsp+8],rbx ; mov [rsp+10h],rsi ; push rdi ; sub rsp,40h   (5+5+1+4)
  const uint8_t a[] = {0x48,0x89,0x5C,0x24,0x08, 0x48,0x89,0x74,0x24,0x10, 0x57, 0x48,0x83,0xEC,0x40, 0x90,0x90,0x90};
  EXPECT(cf::PrologueLength(a, sizeof(a), 5) == 5, "one 5 byte mov is enough for 5");
  EXPECT(cf::PrologueLength(a, sizeof(a), 6) == 10, "needs a second whole instruction for 6");
  // mov r11,rsp ; push rbx (3+1) ; push rsi ; sub rsp,28h
  const uint8_t b[] = {0x4C,0x8B,0xDC, 0x53, 0x56, 0x48,0x83,0xEC,0x28};
  EXPECT(cf::PrologueLength(b, sizeof(b), 5) == 5, "3+1+1 bytes");
  // push rbp ; mov rbp,rsp ; sub rsp,imm32 ; nop
  const uint8_t c[] = {0x55, 0x48,0x8B,0xEC, 0x48,0x81,0xEC,0x00,0x01,0x00,0x00, 0x90};
  EXPECT(cf::PrologueLength(c, sizeof(c), 5) == 11, "push+mov is 4 bytes, so sub imm32 is needed too");
  // lea rax,[rsp+disp32] ; mov eax, imm32
  const uint8_t d[] = {0x48,0x8D,0x84,0x24,0x00,0x01,0x00,0x00, 0xB8,0x01,0x00,0x00,0x00};
  EXPECT(cf::PrologueLength(d, sizeof(d), 5) == 8, "SIB + disp32");
  EXPECT(cf::PrologueLength(d, sizeof(d), 9) == 13, "mov eax, imm32");
  // 66 0F 1F 44 00 00 : multi-byte nop
  const uint8_t n[] = {0x66,0x0F,0x1F,0x44,0x00,0x00, 0x90};
  EXPECT(cf::PrologueLength(n, sizeof(n), 5) == 6, "multi byte nop");
  // 66 48 81 EC imm32 : REX.W overrides the 66 prefix, so the immediate is 4 bytes (8 total)
  const uint8_t w[] = {0x66,0x48,0x81,0xEC,0x00,0x01,0x00,0x00, 0x90};
  EXPECT(cf::PrologueLength(w, sizeof(w), 5) == 8, "REX.W overrides operand-size prefix (81)");
  // 66 48 C7 C0 imm32 : same for C7
  const uint8_t w7[] = {0x66,0x48,0xC7,0xC0,0x01,0x00,0x00,0x00, 0x90};
  EXPECT(cf::PrologueLength(w7, sizeof(w7), 5) == 8, "REX.W overrides operand-size prefix (C7)");
  // C7 F8 rel32 is XBEGIN (not position independent), C7 C0 imm32 is mov
  const uint8_t xb[] = {0xC7,0xF8,0x10,0x00,0x00,0x00, 0x90};
  EXPECT(cf::PrologueLength(xb, sizeof(xb), 5) == 0, "XBEGIN is rejected");
  // 66 81 EC imm16 : without REX.W the immediate is 2 bytes (6 total)
  const uint8_t o[] = {0x66,0x81,0xEC,0x00,0x01, 0x90};
  EXPECT(cf::PrologueLength(o, sizeof(o), 5) == 5, "66 prefix keeps imm16");
}

void TestPrologueRejected() {
  const uint8_t rip[] = {0x48,0x8B,0x05,0x10,0x00,0x00,0x00};   // mov rax,[rip+10h]
  EXPECT(cf::PrologueLength(rip, sizeof(rip), 5) == 0, "RIP-relative is rejected");
  const uint8_t jmp[] = {0xE9,0x00,0x01,0x00,0x00};             // jmp rel32
  EXPECT(cf::PrologueLength(jmp, sizeof(jmp), 5) == 0, "relative jmp is rejected");
  const uint8_t call[] = {0xE8,0x00,0x01,0x00,0x00};            // call rel32
  EXPECT(cf::PrologueLength(call, sizeof(call), 5) == 0, "call is rejected");
  const uint8_t jmpind[] = {0xFF,0x25,0x00,0x00,0x00,0x00};     // jmp [rip+0]
  EXPECT(cf::PrologueLength(jmpind, sizeof(jmpind), 5) == 0, "indirect jmp is rejected");
  const uint8_t ret[] = {0xC3, 0x90, 0x90, 0x90, 0x90};
  EXPECT(cf::PrologueLength(ret, sizeof(ret), 5) == 0, "ret is rejected");
  const uint8_t shortbuf[] = {0x48,0x89,0x5C};                  // truncated
  EXPECT(cf::PrologueLength(shortbuf, sizeof(shortbuf), 5) == 0, "truncated instruction is rejected");
  const uint8_t jcc[] = {0x74,0x05,0x90,0x90,0x90,0x90};        // jz rel8
  EXPECT(cf::PrologueLength(jcc, sizeof(jcc), 5) == 0, "conditional jump is rejected");
}

void TestJumps() {
  uint8_t abs[cf::kAbsJumpSize];
  cf::WriteAbsJump(abs, 0x1122334455667788ULL);
  const uint8_t expected_abs[] = {0xFF,0x25,0,0,0,0, 0x88,0x77,0x66,0x55,0x44,0x33,0x22,0x11};
  EXPECT(memcmp(abs, expected_abs, sizeof(abs)) == 0, "absolute jump encoding");

  uint8_t rel[cf::kRelJumpSize];
  EXPECT(cf::WriteRelJump(rel, 0x1000, 0x1105), "forward jump in range");
  const uint8_t expected_fwd[] = {0xE9, 0x00,0x01,0x00,0x00};   // 0x1105 - 0x1005
  EXPECT(memcmp(rel, expected_fwd, 5) == 0, "forward rel32");
  EXPECT(cf::WriteRelJump(rel, 0x2000, 0x1000), "backward jump in range");
  const uint8_t expected_back[] = {0xE9, 0xFB,0xEF,0xFF,0xFF};  // 0x1000 - 0x2005 = -0x1005
  EXPECT(memcmp(rel, expected_back, 5) == 0, "backward rel32");
  EXPECT(!cf::WriteRelJump(rel, 0x100000000ULL, 0x10), "out of +-2GB range is refused");
}

// Split a block back into entries.
template <typename C>
std::vector<std::basic_string<C>> Entries(const std::vector<C>& block) {
  std::vector<std::basic_string<C>> v;
  for (size_t i = 0; i < block.size() && block[i] != 0;) {
    std::basic_string<C> e(&block[i]);
    i += e.size() + 1;
    v.push_back(e);
  }
  return v;
}

void TestMergeEnvironment() {
  const char blk[] = "PATH=C:\\x\0VTUNE_LITE_Foo=1\0\0";
  auto m = cf::MergeEnvironment<char>(blk, {"VTUNE_LITE_Foo=2", "vtune_lite_bar=3", "VTUNE_LITE_Baz=4", "BADENTRY", "=x"});
  auto e = Entries(m);
  EXPECT(e.size() == 4, "two existing + two new entries, got " << e.size());
  EXPECT(e.size() == 4 && e[0] == "PATH=C:\\x" && e[1] == "VTUNE_LITE_Foo=1", "existing entries unchanged and in order");
  EXPECT(e.size() == 4 && e[2] == "vtune_lite_bar=3" && e[3] == "VTUNE_LITE_Baz=4", "new entries appended");
  EXPECT(m.size() >= 2 && m[m.size() - 1] == 0 && m[m.size() - 2] == 0, "block ends with a double NUL");

  const char16_t* none = nullptr;
  auto empty = cf::MergeEnvironment<char16_t>(none, {});
  EXPECT(empty.size() == 2 && empty[0] == 0 && empty[1] == 0, "empty block is a double NUL");

  // Hidden "=C:" style entries are kept, and the name is case-insensitive.
  const char drv[] = "=C:=C:\\dir\0Vtune_lite_X=1\0\0";
  auto d = Entries(cf::MergeEnvironment<char>(drv, {"VTUNE_LITE_X=2", "VTUNE_LITE_Y=3"}));
  EXPECT(d.size() == 3 && d[0] == "=C:=C:\\dir" && d[1] == "Vtune_lite_X=1" && d[2] == "VTUNE_LITE_Y=3",
         "drive entries kept, names compared case-insensitively");
}

void TestChildMarker() {
  uint32_t pid = 0;
  EXPECT(cf::ChildMarkerName(1234) == ".child.1234", "marker name");
  EXPECT(cf::ParseChildMarkerPid(cf::ChildMarkerName(77), pid) && pid == 77, "round trip");
  EXPECT(!cf::ParseChildMarkerPid(".child.", pid), "no pid");
  EXPECT(!cf::ParseChildMarkerPid(".child.1x", pid), "non-digit");
  EXPECT(!cf::ParseChildMarkerPid("metrics.5.q", pid), "other file");
  EXPECT(!cf::ParseChildMarkerPid(".child.99999999999", pid), "overflow");
}

void TestMetricFilePid() {
  uint32_t pid = 0;
  EXPECT(cf::ParseMetricQueryFilePid(".metrics.1234.q", pid) && pid == 1234, "legacy name");
  EXPECT(cf::ParseMetricQueryFilePid("metrics.77.q", pid) && pid == 77, "result-dir name");
  EXPECT(!cf::ParseMetricQueryFilePid(".metrics..q", pid), "empty pid");
  EXPECT(!cf::ParseMetricQueryFilePid(".metrics.12a.q", pid), "non-digit pid");
  EXPECT(!cf::ParseMetricQueryFilePid(".metrics.12.t", pid), "wrong suffix");
  EXPECT(!cf::ParseMetricQueryFilePid(".0.GROUP.12.t", pid), "sampling file");
  EXPECT(!cf::ParseMetricQueryFilePid(".metrics.99999999999.q", pid), "pid overflow");
  EXPECT(!cf::ParseMetricQueryFilePid("metrics.q", pid), "no pid");
}

}  // namespace

int main() {
  TestChildCreationFlags();
  TestToolLauncher();
  TestAbsolutizePath();
  TestPrologue();
  TestPrologueRejected();
  TestJumps();
  TestMergeEnvironment();
  TestChildMarker();
  TestMetricFilePid();
  if (failures != 0) {
    std::cerr << failures << " check(s) failed" << std::endl;
    return 1;
  }
  std::cout << "child_follow_test: all checks passed" << std::endl;
  return 0;
}
