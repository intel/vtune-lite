//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================
//
// Kernel ISA Extraction
//
// Given a module's native binary (zeModuleGetNativeBinary()), GetKernelBinary() finds a
// named kernel's ISA and the architecture it was compiled for. The ISA is the kernel's
// ".text.<mangled name>" section, without its padding (GenCodeSize()); the architecture
// is in IGC's compatibility notes. Container reading is elf64_reader.h's.
//
// The ISA is a view into the caller's buffer, which must outlive it.
//
// References:
//   Intel Graphics Compiler, the ZEBIN specification (elf.md):
//   https://github.com/intel/intel-graphics-compiler/tree/master/IGC/ZEBinWriter/zebin/spec
//
//==============================================================

#ifndef VTUNE_LITE_UTILS_KERNEL_EXTRACTOR_H_
#define VTUNE_LITE_UTILS_KERNEL_EXTRACTOR_H_

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <string>
#include <vector>

#include "elf64_reader.h"

// ---------------------------------------------------------------------------
// Which architecture the code was built for
// ---------------------------------------------------------------------------
//
// Recorded in ".note.intelgt.compat" as standard ELF notes (name size, descriptor size,
// type, name, descriptor) with owner "IntelGT". elf.md does not specify padding; IGC pads
// to 4 bytes, not the gABI's 8 for ELF64.

constexpr const char* kIntelGtNoteSectionName = ".note.intelgt.compat";
constexpr const char* kIntelGtNoteOwner = "IntelGT";
constexpr uint64_t kIntelGtNoteAlignment = 4;

// The NT_INTELGT_* note types from elf.md. Only the three naming an architecture are
// decoded.
constexpr uint32_t kIntelGtNoteProductFamily = 1;   // PRODUCT_FAMILY, u32
constexpr uint32_t kIntelGtNoteGfxCoreFamily = 2;   // GFXCORE_FAMILY, u32
constexpr uint32_t kIntelGtNoteTargetMetadata = 3;  // TargetMetadata bitfield, u32
constexpr uint32_t kIntelGtNoteZebinVersion = 4;    // "<major>.<minor>", NUL-terminated
constexpr uint32_t kIntelGtNoteVisaAbiVersion = 5;  // u32; absent unless stack calls
constexpr uint32_t kIntelGtNoteProductConfig = 6;   // AOT product config, u32
constexpr uint32_t kIntelGtNoteIndirectAccessDetectionVersion = 7;   // u32
constexpr uint32_t kIntelGtNoteIndirectAccessBufferMajorVersion = 8;  // u32

// What a module binary was built for, as IGC recorded it. 0 means not recorded (0 is
// never a valid value).
struct GenArchitecture {
  // GFXCORE_FAMILY, e.g. IGFX_GEN12LP_CORE = 18, IGFX_XE_HPC_CORE = 0x0C08
  // (igfxfmid.h).
  uint32_t gfx_core_family_ = 0;
  // PRODUCT_FAMILY, e.g. IGFX_TIGERLAKE_LP = 29, IGFX_PVC = 1271.
  uint32_t product_family_ = 0;
  // The AOT product config, packed like ze_device_ip_version_ext_t::ipVersion, and
  // superseding the two above. ArchitectureToIgaGen() (kernel_disassembler.h) takes it
  // as is, falling back to gfx_core_family_, so the binary alone picks the disassembler.
  uint32_t product_config_ = 0;

  bool Valid() const {
    return gfx_core_family_ != 0 || product_family_ != 0 || product_config_ != 0;
  }
};

// Decodes the compatibility notes from already-read sections. Returns true and fills
// out_architecture if any value was recorded; otherwise returns false and leaves it
// untouched. binary/binary_size is the buffer the sections came from, used only for
// e_machine. warn_when_absent reports a failure on std::cerr.
inline bool ReadGenArchitectureNotes(const uint8_t* binary, size_t binary_size,
                                     const std::vector<Elf64Section>& sections,
                                     GenArchitecture& out_architecture, bool warn_when_absent) {
  auto fail = [warn_when_absent](const std::string& message) {
    if (warn_when_absent) {
      std::cerr << "[WARNING] Cannot read the architecture of the module binary: " << message
                << std::endl;
    }
    return false;
  };

  const int64_t index = FindElf64Section(sections, kIntelGtNoteSectionName);
  if (index < 0) {
    // Safe: ReadElf64Sections() has checked the header is complete.
    ByteCursor header(binary, static_cast<uint64_t>(binary_size));
    header.Seek(kElf64MachineOffset);
    const uint16_t machine = header.U16();
    if (!header.Ok() || machine != kElf64MachineIntelGt) {
      return fail("ELF container is not a ZeBin (e_machine is not EM_INTELGT)");
    }
    return fail(std::string("ZeBin holds no \"") + kIntelGtNoteSectionName + "\" section");
  }
  const Elf64Section& section = sections[index];
  if (!section.HasContents()) {
    return fail(section.size_ == 0
                    ? "the compatibility note section is empty"
                    : "the compatibility note section lies outside the module binary");
  }

  // Accumulated locally so a failure leaves the caller's value alone. The first of a
  // repeated note wins.
  GenArchitecture found;
  auto keep = [](uint32_t& slot, uint32_t value) {
    if (slot == 0) {
      slot = value;
    }
  };

  ByteCursor notes(section.data_, section.size_);
  bool truncated = false;
  while (!notes.Done()) {
    const uint32_t name_size = notes.U32();
    const uint32_t descriptor_size = notes.U32();
    const uint32_t type = notes.U32();
    // Padded in 64 bits, since rounding up a size near 2^32 overflows 32 bits.
    const uint64_t padded_name = (static_cast<uint64_t>(name_size) + kIntelGtNoteAlignment - 1) &
                                 ~(kIntelGtNoteAlignment - 1);
    const uint64_t padded_descriptor =
        (static_cast<uint64_t>(descriptor_size) + kIntelGtNoteAlignment - 1) &
        ~(kIntelGtNoteAlignment - 1);
    const uint8_t* name = notes.Take(padded_name);
    const uint8_t* descriptor = notes.Take(padded_descriptor);
    if (!notes.Ok()) {
      // Keep the notes already read.
      truncated = true;
      break;
    }
    // The owner name is NUL-terminated and its size includes the NUL.
    if (name_size == 0 || name[name_size - 1] != 0 ||
        std::string(reinterpret_cast<const char*>(name), name_size - 1) != kIntelGtNoteOwner) {
      continue;  // another owner's note
    }
    // The architecture notes are all u32.
    if (descriptor_size != sizeof(uint32_t)) {
      continue;
    }
    const uint32_t value = Elf64ReadU32(descriptor);
    switch (type) {
      case kIntelGtNoteGfxCoreFamily:
        keep(found.gfx_core_family_, value);
        break;
      case kIntelGtNoteProductFamily:
        keep(found.product_family_, value);
        break;
      case kIntelGtNoteProductConfig:
        keep(found.product_config_, value);
        break;
      default:
        // the other types name no architecture
        break;
    }
  }

  if (!found.Valid()) {
    return fail(truncated ? "the compatibility notes are truncated"
                          : "the compatibility notes record no architecture");
  }
  out_architecture = found;
  return true;
}

// ---------------------------------------------------------------------------
// Fat binaries
// ---------------------------------------------------------------------------
//
// ocloc built for more than one target emits an ar archive: "!<arch>\n", then members,
// each behind a 60-byte header whose bytes 48-57 are its size in decimal, and padded to
// an even offset. The members are per-target zebins, padding and generic IR. OpenCL's
// CL_PROGRAM_BINARIES returns the archive as given, where Level Zero's
// zeModuleGetNativeBinary returns the zebin the driver chose.

constexpr const char* kArMagic = "!<arch>\n";
constexpr size_t kArMagicSize = 8;
constexpr size_t kArHeaderSize = 60;
constexpr size_t kArSizeOffset = 48;
constexpr size_t kArSizeLength = 10;

inline bool IsArArchive(const uint8_t* binary, size_t binary_size) {
  return binary_size >= kArMagicSize && std::memcmp(binary, kArMagic, kArMagicSize) == 0;
}

// Finds the zebin in an ar archive whose product config is ip_version (packed like
// ze_device_ip_version_ext_t::ipVersion). Returns true and points out_member into binary
// on success; returns false if there is no such member or the archive is truncated.
inline bool FindArchiveZebin(const uint8_t* binary, size_t binary_size, uint32_t ip_version,
                             const uint8_t*& out_member, size_t& out_member_size) {
  if (!IsArArchive(binary, binary_size)) {
    return false;
  }
  for (size_t offset = kArMagicSize; offset + kArHeaderSize <= binary_size;) {
    uint64_t size = 0;
    for (size_t i = kArSizeOffset; i < kArSizeOffset + kArSizeLength; ++i) {
      const uint8_t digit = binary[offset + i];
      if (digit < '0' || digit > '9') {
        break;  // space-padded
      }
      size = size * 10 + (digit - '0');
    }
    const size_t data = offset + kArHeaderSize;
    if (size > binary_size - data) {
      return false;
    }

    // ELF magic checked first, so ReadElf64Sections() does not warn about padding and IR.
    const uint8_t* member = binary + data;
    std::vector<Elf64Section> sections;
    GenArchitecture architecture;
    if (size >= kElf64MagicSize && std::memcmp(member, "\x7F" "ELF", kElf64MagicSize) == 0 &&
        ReadElf64Sections(member, size, sections) == Elf64Status::kOk &&
        ReadGenArchitectureNotes(member, size, sections, architecture, false) &&
        architecture.product_config_ == ip_version) {
      out_member = member;
      out_member_size = static_cast<size_t>(size);
      return true;
    }

    offset = data + size + (size & 1);
  }
  return false;
}

// ---------------------------------------------------------------------------
// The encoding, only as far as an instruction's length
// ---------------------------------------------------------------------------

constexpr uint32_t kGenIsaCompactedSize = 8;
constexpr uint32_t kGenIsaUncompactedSize = 16;
// Compaction control: bit 29 of the first dword, on every platform IGA supports.
constexpr uint32_t kGenIsaCompactionBit = 29;

// The encoded length of the instruction at 'instruction', whose first four bytes must
// be readable. Read byte by byte, since the buffer may be unaligned.
inline uint32_t GenIsaInstructionLength(const uint8_t* instruction) {
  const uint32_t word = static_cast<uint32_t>(instruction[0]) |
                        (static_cast<uint32_t>(instruction[1]) << 8) |
                        (static_cast<uint32_t>(instruction[2]) << 16) |
                        (static_cast<uint32_t>(instruction[3]) << 24);
  return ((word >> kGenIsaCompactionBit) & 1u) != 0 ? kGenIsaCompactedSize
                                                    : kGenIsaUncompactedSize;
}

// Where the trailing run of zero bytes (IGC's alignment padding) begins, or isa_size
// if the last byte is not zero.
inline size_t GenIsaPaddingStart(const uint8_t* isa, size_t isa_size) {
  if (isa == nullptr) {
    return 0;
  }
  size_t start = isa_size;
  while (start > 0 && isa[start - 1] == 0) {
    --start;
  }
  return start;
}

// Whether the instruction has nothing but an opcode: a bare "nop" or all zeros, which
// after the kernel's last instruction is padding. Checked by encoding, not opcode
// number, since opcodes differ across platforms. 'length' must be the instruction's
// own length, with all its bytes readable.
inline bool GenIsaIsPaddingInstruction(const uint8_t* instruction, uint32_t length) {
  // Every bit after the opcode byte must be clear, except the compaction bit.
  constexpr uint8_t kCompactionByteBit = 1u << (kGenIsaCompactionBit - 24);
  if (instruction[1] != 0 || instruction[2] != 0 ||
      (instruction[3] & static_cast<uint8_t>(~kCompactionByteBit)) != 0) {
    return false;
  }
  for (uint32_t i = 4; i < length; ++i) {
    if (instruction[i] != 0) {
      return false;
    }
  }
  return true;
}

// The size of the code in an ISA buffer: the end of the last whole instruction that
// is not padding. Walks instruction lengths from the start, since the zero run can
// begin inside an instruction and a trailing nop is padding too. 0 if there is no
// code.
inline uint64_t GenCodeSize(const uint8_t* isa, size_t isa_size) {
  const size_t padding_start = GenIsaPaddingStart(isa, isa_size);
  uint64_t at = 0;
  uint64_t code_end = 0;
  while (at < padding_start && at + kGenIsaCompactedSize <= isa_size) {
    const uint32_t length = GenIsaInstructionLength(isa + at);
    if (length > isa_size - at) {
      break;
    }
    if (!GenIsaIsPaddingInstruction(isa + at, length)) {
      code_end = at + length;
    }
    at += length;
  }
  return code_end;
}

// ---------------------------------------------------------------------------
// One kernel's code, and what decodes it
// ---------------------------------------------------------------------------

// One kernel's ISA, as a view into its module binary, with the binary's architecture.
// Valid only while that buffer is alive and unmodified.
struct KernelBinaryView {
  const uint8_t* data_ = nullptr;
  size_t size_ = 0;
  // The section the ISA came from (".text.<mangled name>").
  std::string section_name_;
  // What the module was compiled for; not Valid() if the binary does not record it.
  GenArchitecture architecture_;

  // The code size in bytes (GenCodeSize()), the extent IPs are matched against. 0 if
  // never filled, or if the section holds no code.
  size_t Size() const { return size_; }
};

// Finds the ISA of the kernel with mangled name kernel_name in a module binary. Returns
// true and fills out_kernel_binary on success; a missing architecture is not a failure.
// Returns false, leaving out_kernel_binary untouched, if:
//   - the buffer is not an ELF64 little-endian container (a pre-ZeBin binary is raw ISA)
//   - the container is malformed or truncated
//   - no section holds the kernel's code
//   - the section has no bytes: SHT_NOBITS, empty, or outside the buffer
// Failures are reported on std::cerr as "[WARNING] ...", the first two by
// ReadElf64Sections().
inline bool GetKernelBinary(const uint8_t* binary, size_t binary_size,
                            const std::string& kernel_name, KernelBinaryView& out_kernel_binary) {
  auto fail = [&kernel_name](const std::string& message) {
    std::cerr << "[WARNING] Cannot get the binary of kernel " << kernel_name << ": " << message
              << std::endl;
    return false;
  };

  if (kernel_name.empty()) {
    // not through fail(), which prints the name
    std::cerr << "[WARNING] Cannot get a kernel's binary: no kernel name to look up" << std::endl;
    return false;
  }

  std::vector<Elf64Section> sections;
  const Elf64Status status = ReadElf64Sections(binary, binary_size, sections);
  if (status != Elf64Status::kOk) {
    // already reported by ReadElf64Sections()
    return false;
  }

  const std::string want = Elf64KernelTextSectionName(kernel_name);
  const int64_t index = FindElf64Section(sections, want);
  if (index < 0) {
    return fail("no section holds this kernel's code");
  }

  const Elf64Section& section = sections[index];
  if (section.type_ == kElf64ShtNoBits) {
    return fail("the kernel's section occupies no space in the module binary");
  }
  if (section.size_ == 0) {
    return fail("the kernel's section is empty");
  }
  if (section.data_ == nullptr) {
    return fail("the kernel's section lies outside the module binary");
  }

  // Into a local, so a binary with no architecture leaves the default rather than a
  // reused view's old value. Silent: the architecture is optional.
  GenArchitecture architecture;
  (void)ReadGenArchitectureNotes(binary, binary_size, sections, architecture, false);

  // The narrowing is safe: the section is inside a buffer of size_t bytes.
  out_kernel_binary.data_ = section.data_;
  out_kernel_binary.size_ = static_cast<size_t>(
      GenCodeSize(section.data_, static_cast<size_t>(section.size_)));
  out_kernel_binary.section_name_ = want;
  out_kernel_binary.architecture_ = architecture;
  return true;
}

// ---------------------------------------------------------------------------
// Shared functions
// ---------------------------------------------------------------------------
//
// A function that is not inlined and may be called by several kernels is compiled once,
// into the module's ".text.Intel_Symbol_Table_Void_Program". The driver lists that
// section as a kernel of this name, though it is never launched, so it can be created and
// given a base address like any kernel. Each function in it is an STT_FUNC symbol of that
// section. A kernel calls one through relocations of its ".text.<kernel>" section (and a
// shared function calls another through the void program's own relocations): the call
// target's address is patched in as R_ZE_SYM_ADDR (64-bit) or as R_ZE_SYM_ADDR_32 and
// R_ZE_SYM_ADDR_32_HI (low and high halves) against the callee's symbol.

// The pseudo-kernel holding a module's shared functions (NEO:
// Zebin::Elf::SectionNames::externalFunctions).
constexpr const char* kSharedFunctionsKernelName = "Intel_Symbol_Table_Void_Program";

// The ZeBin relocation types that patch in a symbol's address (NEO RelocTypeZebin).
constexpr uint32_t kZeRelocSymAddr = 1;      // R_ZE_SYM_ADDR
constexpr uint32_t kZeRelocSymAddr32 = 2;    // R_ZE_SYM_ADDR_32
constexpr uint32_t kZeRelocSymAddr32Hi = 3;  // R_ZE_SYM_ADDR_32_HI

// Whether a module binary has shared functions. Only the section header table is read,
// and a binary that is not ELF (a pre-ZeBin one is raw ISA) is a quiet false, so this is
// cheap enough to ask of every module.
inline bool HasSharedFunctions(const uint8_t* binary, size_t binary_size) {
  if (binary == nullptr || binary_size < kElf64HeaderSize || binary[0] != 0x7F ||
      binary[1] != 'E' || binary[2] != 'L' || binary[3] != 'F') {
    return false;
  }
  std::vector<Elf64Section> sections;
  if (ReadElf64Sections(binary, binary_size, sections) != Elf64Status::kOk) {
    return false;  // already reported
  }
  return FindElf64Section(sections, Elf64KernelTextSectionName(kSharedFunctionsKernelName)) >= 0;
}

// One shared function: where it is in the void program, and the shared functions it
// calls itself (indices into SharedFunctions::functions_).
struct SharedFunction {
  std::string name_;
  uint64_t offset_ = 0;
  uint64_t size_ = 0;
  std::vector<size_t> callees_;
};

// A module's shared functions, by offset in the void program.
struct SharedFunctions {
  // The void program's section, or -1 if the module has none.
  int64_t section_index_ = -1;
  std::vector<SharedFunction> functions_;

  static constexpr size_t kNone = static_cast<size_t>(-1);

  // The index of the function covering offset, or kNone.
  size_t FindByOffset(uint64_t offset) const {
    auto it = std::upper_bound(
        functions_.begin(), functions_.end(), offset,
        [](uint64_t value, const SharedFunction& function) { return value < function.offset_; });
    if (it == functions_.begin()) {
      return kNone;
    }
    --it;
    if (offset - it->offset_ >= it->size_) {
      return kNone;
    }
    return static_cast<size_t>(it - functions_.begin());
  }
};

// Calls visit(r_offset, target) for every address relocation of section text_index whose
// symbol is defined in section target_index: r_offset is the patched place in text_index,
// target the offset in target_index it points at. Entries
// that do not fit their table are skipped, so a malformed binary yields fewer calls, never
// a read out of bounds.
template <typename Visit>
inline void ForEachAddressRelocationInto(const std::vector<Elf64Section>& sections,
                                         uint64_t text_index, uint64_t target_index,
                                         Visit&& visit) {
  for (const Elf64Section& relocations : sections) {
    const bool is_rela = relocations.type_ == kElf64ShtRela;
    const bool is_rel = relocations.type_ == kElf64ShtRel;
    // The .debug_* sections' relocations use the same type numbers, so only those
    // patching this code section are read.
    if ((!is_rela && !is_rel) || relocations.info_ != text_index ||
        !relocations.HasContents() || relocations.link_ >= sections.size()) {
      continue;
    }
    const Elf64Section& symbols = sections[relocations.link_];
    if (!symbols.HasContents()) {
      continue;
    }
    const uint64_t abi_size = is_rela ? kElf64RelaSize : kElf64RelSize;
    const uint64_t stride =
        (relocations.entry_size_ >= abi_size) ? relocations.entry_size_ : abi_size;
    const uint64_t symbol_stride =
        (symbols.entry_size_ >= kElf64SymSize) ? symbols.entry_size_ : kElf64SymSize;

    ByteCursor entries(relocations.data_, relocations.size_);
    for (uint64_t at = 0; at + stride <= relocations.size_; at += stride) {
      entries.Seek(at + kElf64RelOffsetOffset);
      const uint64_t r_offset = entries.U64();
      entries.Seek(at + kElf64RelInfoOffset);
      const uint64_t r_info = entries.U64();
      // An SHT_REL addend is in the patched instruction, not a plain value: the symbol
      // alone names the target, which is how IGC emits calls (one symbol per function).
      uint64_t addend = 0;
      if (is_rela) {
        entries.Seek(at + kElf64RelaAddendOffset);
        addend = entries.U64();
      }
      if (!entries.Ok()) {
        break;
      }
      const uint32_t type = static_cast<uint32_t>(r_info & 0xFFFFFFFFu);
      if (type != kZeRelocSymAddr && type != kZeRelocSymAddr32 && type != kZeRelocSymAddr32Hi) {
        continue;
      }

      const uint64_t symbol_index = r_info >> 32;
      if (symbol_index > symbols.size_ / symbol_stride) {
        continue;
      }
      const uint64_t symbol_at = symbol_index * symbol_stride;
      if (!Elf64RangeInBounds(symbol_at, kElf64SymSize, symbols.size_)) {
        continue;
      }
      ByteCursor symbol(symbols.data_, symbols.size_);
      symbol.Seek(symbol_at + kElf64SymShndxOffset);
      const uint16_t section_index = symbol.U16();
      symbol.Seek(symbol_at + kElf64SymValueOffset);
      const uint64_t value = symbol.U64();
      if (!symbol.Ok() || section_index != target_index) {
        continue;
      }
      visit(r_offset, value + addend);
    }
  }
}

// Reads a module's shared functions and the calls among them from its already-read
// sections. Returns false, with out empty, if the module has no void program or no
// symbol names a function in it.
inline bool ReadSharedFunctions(const std::vector<Elf64Section>& sections,
                                SharedFunctions& out) {
  out = SharedFunctions();
  const int64_t void_index =
      FindElf64Section(sections, Elf64KernelTextSectionName(kSharedFunctionsKernelName));
  if (void_index < 0) {
    return false;
  }

  for (const Elf64Section& symbols : sections) {
    if (symbols.type_ != kElf64ShtSymTab || !symbols.HasContents()) {
      continue;
    }
    StringTableView names;
    if (symbols.link_ < sections.size()) {
      names.data_ = sections[symbols.link_].data_;
      names.size_ = sections[symbols.link_].size_;
    }
    const uint64_t stride =
        (symbols.entry_size_ >= kElf64SymSize) ? symbols.entry_size_ : kElf64SymSize;
    ByteCursor symbol(symbols.data_, symbols.size_);
    for (uint64_t at = 0; at + kElf64SymSize <= symbols.size_; at += stride) {
      symbol.Seek(at + kElf64SymNameOffset);
      const uint32_t name_offset = symbol.U32();
      symbol.Seek(at + kElf64SymInfoOffset);
      const uint8_t info = symbol.U8();
      symbol.Seek(at + kElf64SymShndxOffset);
      const uint16_t section_index = symbol.U16();
      symbol.Seek(at + kElf64SymValueOffset);
      const uint64_t value = symbol.U64();
      symbol.Seek(at + kElf64SymSizeOffset);
      const uint64_t size = symbol.U64();
      if (!symbol.Ok()) {
        break;
      }
      if ((info & 0x0F) != kElf64SttFunc || section_index != static_cast<uint64_t>(void_index) ||
          size == 0) {
        continue;
      }
      std::string name;
      // The section's own symbol spans the whole section; it is not a function.
      if (!names.Get(name_offset, name) || name.empty() || name == kSharedFunctionsKernelName) {
        continue;
      }
      out.functions_.push_back({std::move(name), value, size, {}});
    }
  }
  if (out.functions_.empty()) {
    return false;
  }

  std::sort(out.functions_.begin(), out.functions_.end(),
            [](const SharedFunction& a, const SharedFunction& b) { return a.offset_ < b.offset_; });
  out.section_index_ = void_index;

  // Calls between shared functions: each relocation of the void program, attributed to the
  // function holding the patched instruction.
  const uint64_t void_section = static_cast<uint64_t>(void_index);
  ForEachAddressRelocationInto(sections, void_section, void_section,
                               [&out](uint64_t r_offset, uint64_t target) {
    const size_t caller = out.FindByOffset(r_offset);
    const size_t callee = out.FindByOffset(target);
    if (caller == SharedFunctions::kNone || callee == SharedFunctions::kNone || callee == caller) {
      return;
    }
    std::vector<size_t>& callees = out.functions_[caller].callees_;
    if (std::find(callees.begin(), callees.end(), callee) == callees.end()) {
      callees.push_back(callee);
    }
  });
  return true;
}

// The shared functions the kernel with code section ".text.<kernel_name>" calls, directly
// or through other shared functions, as indices into shared.functions_ in offset order.
// Empty if it calls none or the module has none.
inline std::vector<size_t> FindSharedFunctionCalls(const std::vector<Elf64Section>& sections,
                                                   const std::string& kernel_name,
                                                   const SharedFunctions& shared) {
  std::vector<size_t> found;
  if (shared.section_index_ < 0) {
    return found;
  }
  const int64_t text_index = FindElf64Section(sections, Elf64KernelTextSectionName(kernel_name));
  if (text_index < 0 || text_index == shared.section_index_) {
    return found;
  }

  std::vector<bool> seen(shared.functions_.size(), false);
  std::vector<size_t> pending;
  ForEachAddressRelocationInto(sections, static_cast<uint64_t>(text_index),
                               static_cast<uint64_t>(shared.section_index_),
                               [&](uint64_t /* r_offset */, uint64_t target) {
    const size_t callee = shared.FindByOffset(target);
    if (callee != SharedFunctions::kNone && !seen[callee]) {
      seen[callee] = true;
      pending.push_back(callee);
    }
  });
  // Worklist over the calls among shared functions; seen stops recursion.
  while (!pending.empty()) {
    const size_t function = pending.back();
    pending.pop_back();
    for (const size_t callee : shared.functions_[function].callees_) {
      if (!seen[callee]) {
        seen[callee] = true;
        pending.push_back(callee);
      }
    }
  }
  for (size_t i = 0; i < seen.size(); ++i) {
    if (seen[i]) {
      found.push_back(i);
    }
  }
  return found;
}

#endif  // VTUNE_LITE_UTILS_KERNEL_EXTRACTOR_H_
