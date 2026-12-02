//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================
//
// Kernel Instruction Offset -> Source Location
//
// Maps an instruction offset in a kernel to its source file, line and column, using
// the DWARF line number program in the module binary's ".debug_line" (versions 2-5,
// implemented from the spec). Of ".debug_info" only each compile unit's own entry is
// read, for the DW_AT_comp_dir that DWARF 2-4 file names are relative to.
//
// IGC emits one unit per kernel, and a unit does not name its kernel, so it is found
// through ".rela.debug_line": the relocations against the kernel's ".text.<mangled
// name>" section fall in its unit. In an unlinked ZeBin the DW_LNE_set_address
// operands are placeholders: the address is the relocation's (symbol + addend), an
// offset in the section. It is not always 0: the shared functions in
// Intel_Symbol_Table_Void_Program start after the section's own entry code. It is used
// only if every sequence has such a relocation and the rows fit in the section;
// otherwise the rows are normalized against their lowest, taken as the kernel's entry.
//
// Building a table is the costly part and a lookup is a binary search, so build once
// per kernel: ResolveAllKernelInstructions() returns the whole mapping, and
// FindSourceLocation() looks offsets up in it.
//
// References:
//   DWARF Debugging Information Format, Version 5, Section 6.2 (Line Number
//   Information) https://dwarfstd.org/doc/DWARF5.pdf
//   DWARF Debugging Information Format, Version 4, Section 6.2
//   https://dwarfstd.org/doc/DWARF4.pdf
//
//==============================================================

#ifndef VTUNE_LITE_UTILS_SOURCE_RESOLVER_H_
#define VTUNE_LITE_UTILS_SOURCE_RESOLVER_H_

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <iostream>
#include <map>
#include <set>
#include <string>
#include <vector>

// ELF64 sections and ByteCursor.
#include "elf64_reader.h"

// ---------------------------------------------------------------------------
// What a lookup produces
// ---------------------------------------------------------------------------

// Where one instruction came from, as the line table records it.
struct SourceLocation {
  std::string file_path_;  // As the line table spells it, directory prefix applied
  // The line table's own spelling of file_path_ before the compilation directory was
  // put in front of it, relative to that directory; empty if file_path_ took none. A
  // binary built on another machine names a compilation directory that may not exist
  // here, where this spelling still finds the file from the working directory.
  std::string relative_path_;
  uint32_t line_ = 0;      // 1-based; 0 means the row deliberately had no line
  uint32_t column_ = 0;    // 1-based; 0 means "anywhere on the line"
  // The kernel-relative range the row covers.
  uint64_t range_offset_ = 0;
  uint64_t range_size_ = 0;
  // The first instruction of a statement (a recommended breakpoint).
  bool is_statement_ = false;
};

// The relocations against ".debug_line", sorted by CollectRelocations() for binary
// search.
struct Relocations {
  // Offsets of relocations naming the kernel's ".text." section, each on the
  // DW_LNE_set_address operand of one of its sequences.
  std::vector<uint64_t> offsets_;
  // Every relocation as (offset patched, value), for DWARF 5 string references whose
  // in-place value is 0.
  std::vector<std::pair<uint64_t, uint64_t>> values_;
  // The relocations naming the kernel whose value is an offset in its section, as
  // (offset patched, offset in the section): the symbol is in the section, or is a
  // value-0 stand-in for it (IGC's). See SectionOffset().
  std::vector<std::pair<uint64_t, uint64_t>> section_offsets_;

  // Whether a relocation names the kernel's section at exactly this offset.
  bool Names(uint64_t offset) const {
    return std::binary_search(offsets_.begin(), offsets_.end(), offset);
  }

  // Whether any lands in [begin, end), e.g. a unit.
  bool NamesRange(uint64_t begin, uint64_t end) const {
    const auto it = std::lower_bound(offsets_.begin(), offsets_.end(), begin);
    return it != offsets_.end() && *it < end;
  }

  bool Lookup(uint64_t offset, uint64_t& out_value) const {
    return Find(values_, offset, out_value);
  }

  // The offset in the kernel's section that the relocation at offset patches in, e.g.
  // where a DW_LNE_set_address sequence starts. False if none, or if its symbol's value
  // is not known to be section-relative.
  bool SectionOffset(uint64_t offset, uint64_t& out_value) const {
    return Find(section_offsets_, offset, out_value);
  }

 private:
  static bool Find(const std::vector<std::pair<uint64_t, uint64_t>>& table, uint64_t offset,
                   uint64_t& out_value) {
    const auto it = std::lower_bound(
        table.begin(), table.end(), offset,
        [](const std::pair<uint64_t, uint64_t>& entry, uint64_t at) { return entry.first < at; });
    if (it == table.end() || it->first != offset) {
      return false;
    }
    out_value = it->second;
    return true;
  }
};

// Reads the relocations whose sh_info is ".debug_line". One names the kernel if its
// symbol is in the kernel's ".text." section (text_index; an assembler's section
// symbol) or is named after it (text_section_name; IGC's symbols, whose st_shndx is
// the patched section).
inline void CollectRelocations(const std::vector<Elf64Section>& sections, uint32_t debug_line_index,
                               uint32_t text_index, const std::string& text_section_name,
                               const Elf64Section& debug_line, Relocations& out_relocations) {
  std::vector<uint64_t>& out_offsets = out_relocations.offsets_;
  out_offsets.clear();
  out_relocations.values_.clear();
  out_relocations.section_offsets_.clear();
  for (const Elf64Section& relocations : sections) {
    const bool is_rela = relocations.type_ == kElf64ShtRela;
    const bool is_rel = relocations.type_ == kElf64ShtRel;
    // data_ is nullptr if sh_offset/sh_size are outside the file; size_ is then
    // unchecked and must not size the reserve below.
    if ((!is_rela && !is_rel) || relocations.info_ != debug_line_index || relocations.data_ == nullptr) {
      continue;
    }
    if (relocations.link_ >= sections.size()) {
      continue;
    }
    const Elf64Section& symbols = sections[relocations.link_];
    if (symbols.data_ == nullptr) {
      continue;
    }
    // Symbol names, if present; the st_shndx test does not need them.
    StringTableView symbol_names;
    if (symbols.link_ < sections.size()) {
      symbol_names.data_ = sections[symbols.link_].data_;
      symbol_names.size_ = sections[symbols.link_].size_;
    }

    // Honour a larger sh_entsize.
    const uint64_t abi_size = is_rela ? kElf64RelaSize : kElf64RelSize;
    const uint64_t stride = (relocations.entry_size_ >= abi_size) ? relocations.entry_size_ : abi_size;

    ByteCursor entries(relocations.data_, relocations.size_);
    out_relocations.values_.reserve(out_relocations.values_.size() +
                                    static_cast<size_t>(relocations.size_ / stride));
    for (uint64_t at = 0; at + stride <= relocations.size_; at += stride) {
      entries.Seek(at + kElf64RelOffsetOffset);
      const uint64_t r_offset = entries.U64();
      entries.Seek(at + kElf64RelInfoOffset);
      const uint64_t r_info = entries.U64();
      if (!entries.Ok()) {
        break;
      }

      // The high half of r_info is the symbol index; the type is not needed.
      const uint64_t symbol_index = r_info >> 32;
      const uint64_t symbol_stride =
          (symbols.entry_size_ >= kElf64SymSize) ? symbols.entry_size_ : kElf64SymSize;
      const uint64_t symbol_at = symbol_index * symbol_stride;
      if (!Elf64RangeInBounds(symbol_at, symbol_stride, symbols.size_)) {
        continue;
      }
      ByteCursor symbol(symbols.data_, symbols.size_);
      symbol.Seek(symbol_at + kElf64SymNameOffset);
      const uint32_t name_offset = symbol.U32();
      symbol.Seek(symbol_at + kElf64SymShndxOffset);
      const uint16_t section_index = symbol.U16();
      symbol.Seek(symbol_at + kElf64SymValueOffset);
      const uint64_t symbol_value = symbol.U64();
      if (!symbol.Ok()) {
        continue;
      }
      // st_name 0 is "no name". The name is compared only if st_shndx did not match.
      bool names_kernel = section_index == text_index;
      if (!names_kernel && name_offset != 0 && !text_section_name.empty()) {
        names_kernel = symbol_names.Equals(name_offset, text_section_name);
      }
      if (names_kernel) {
        out_offsets.push_back(r_offset);
      }

      // SHT_RELA carries the addend; SHT_REL leaves it in the patched bytes.
      uint64_t addend = 0;
      if (is_rela) {
        entries.Seek(at + kElf64RelaAddendOffset);
        addend = entries.U64();
        if (!entries.Ok()) {
          break;
        }
      } else if (Elf64RangeInBounds(r_offset, 4, debug_line.size_) &&
                 debug_line.data_ != nullptr) {
        ByteCursor in_place(debug_line.data_, debug_line.size_);
        in_place.Seek(r_offset);
        addend = in_place.U32();
      }
      out_relocations.values_.push_back({r_offset, symbol_value + addend});
      // A symbol in the section has a value relative to it; a stand-in named after the
      // section (IGC's, in another section) stands for its start only when its value is 0.
      if (names_kernel && (section_index == text_index || symbol_value == 0)) {
        out_relocations.section_offsets_.push_back({r_offset, symbol_value + addend});
      }
    }
  }

  // Stable, so Lookup() returns the first of two relocations at one offset.
  std::sort(out_offsets.begin(), out_offsets.end());
  std::stable_sort(out_relocations.values_.begin(), out_relocations.values_.end(),
                   [](const std::pair<uint64_t, uint64_t>& a,
                      const std::pair<uint64_t, uint64_t>& b) { return a.first < b.first; });
  std::stable_sort(out_relocations.section_offsets_.begin(),
                   out_relocations.section_offsets_.end(),
                   [](const std::pair<uint64_t, uint64_t>& a,
                      const std::pair<uint64_t, uint64_t>& b) { return a.first < b.first; });
}

// ---------------------------------------------------------------------------
// DWARF line number program
// ---------------------------------------------------------------------------

// Standard opcodes, DWARF 5 section 6.2.5.2.
constexpr uint8_t kDwLnsCopy = 1;
constexpr uint8_t kDwLnsAdvancePc = 2;
constexpr uint8_t kDwLnsAdvanceLine = 3;
constexpr uint8_t kDwLnsSetFile = 4;
constexpr uint8_t kDwLnsSetColumn = 5;
constexpr uint8_t kDwLnsNegateStmt = 6;
constexpr uint8_t kDwLnsSetBasicBlock = 7;
constexpr uint8_t kDwLnsConstAddPc = 8;
constexpr uint8_t kDwLnsFixedAdvancePc = 9;
constexpr uint8_t kDwLnsSetPrologueEnd = 10;
constexpr uint8_t kDwLnsSetEpilogueBegin = 11;
constexpr uint8_t kDwLnsSetIsa = 12;

// Extended opcodes, DWARF 5 section 6.2.5.3.
constexpr uint8_t kDwLneEndSequence = 1;
constexpr uint8_t kDwLneSetAddress = 2;
constexpr uint8_t kDwLneDefineFile = 3;  // DWARF 4 and earlier only
constexpr uint8_t kDwLneSetDiscriminator = 4;

// Content type codes for the DWARF 5 directory and file tables, table 7.27.
constexpr uint64_t kDwLnctPath = 1;
constexpr uint64_t kDwLnctDirectoryIndex = 2;

// Attribute forms, table 7.6, that a file or directory entry (including a vendor
// content type) may use.
constexpr uint64_t kDwFormAddr = 0x01;
constexpr uint64_t kDwFormBlock2 = 0x03;
constexpr uint64_t kDwFormBlock4 = 0x04;
constexpr uint64_t kDwFormData2 = 0x05;
constexpr uint64_t kDwFormData4 = 0x06;
constexpr uint64_t kDwFormData8 = 0x07;
constexpr uint64_t kDwFormString = 0x08;
constexpr uint64_t kDwFormBlock = 0x09;
constexpr uint64_t kDwFormBlock1 = 0x0A;
constexpr uint64_t kDwFormData1 = 0x0B;
constexpr uint64_t kDwFormFlag = 0x0C;
constexpr uint64_t kDwFormSdata = 0x0D;
constexpr uint64_t kDwFormStrp = 0x0E;
constexpr uint64_t kDwFormUdata = 0x0F;
constexpr uint64_t kDwFormFlagPresent = 0x19;
constexpr uint64_t kDwFormStrx = 0x1A;
constexpr uint64_t kDwFormData16 = 0x1E;
constexpr uint64_t kDwFormLineStrp = 0x1F;
constexpr uint64_t kDwFormImplicitConst = 0x21;
constexpr uint64_t kDwFormStrx1 = 0x25;
constexpr uint64_t kDwFormStrx2 = 0x26;
constexpr uint64_t kDwFormStrx3 = 0x27;
constexpr uint64_t kDwFormStrx4 = 0x28;
// Forms a debugging information entry may use and a file table entry may not.
constexpr uint64_t kDwFormRefAddr = 0x10;
constexpr uint64_t kDwFormRef1 = 0x11;
constexpr uint64_t kDwFormRef2 = 0x12;
constexpr uint64_t kDwFormRef4 = 0x13;
constexpr uint64_t kDwFormRef8 = 0x14;
constexpr uint64_t kDwFormRefUdata = 0x15;
constexpr uint64_t kDwFormIndirect = 0x16;
constexpr uint64_t kDwFormSecOffset = 0x17;
constexpr uint64_t kDwFormExprloc = 0x18;
constexpr uint64_t kDwFormRefSig8 = 0x20;
// GNU extensions to DWARF 4 (split DWARF and dwz), sized but not decoded.
constexpr uint64_t kDwFormGnuAddrIndex = 0x1F01;
constexpr uint64_t kDwFormGnuStrIndex = 0x1F02;
constexpr uint64_t kDwFormGnuRefAlt = 0x1F20;
constexpr uint64_t kDwFormGnuStrpAlt = 0x1F21;

// The compile unit's tag and the two of its attributes that place its line table's
// files, DWARF 4 sections 7.5.4 and 3.1.1.
constexpr uint64_t kDwTagCompileUnit = 0x11;
constexpr uint64_t kDwAtStmtList = 0x10;
constexpr uint64_t kDwAtCompDir = 0x1B;

// One row of the line table: the registers a source lookup needs.
struct LineRow {
  uint64_t address_ = 0;
  uint64_t file_ = 0;
  uint32_t line_ = 0;
  uint32_t column_ = 0;
  bool is_stmt_ = false;
  // Closes a sequence: its address ends the last range but it is no range itself.
  bool end_sequence_ = false;
  // Where the sequence's DW_LNE_set_address operand sits, which a relocation ties to
  // a kernel; kNoOffset if none.
  uint64_t address_source_ = ~static_cast<uint64_t>(0);
  // The sequence's start as its relocation gives it, as an offset in the kernel's
  // section, minus its in-place DW_LNE_set_address operand (modulo 2^64): adding it
  // makes address_ an offset in the section. Valid only if has_section_offset_.
  uint64_t section_delta_ = 0;
  bool has_section_offset_ = false;
};

constexpr uint64_t kNoOffset = ~static_cast<uint64_t>(0);

// One unit of ".debug_line": the file table its rows name, and the rows themselves.
struct LineUnit {
  uint64_t offset_ = 0;  // Where the unit starts, which relocations point into
  uint64_t end_ = 0;
  uint16_t version_ = 0;
  // Indexed as the rows index it: from 0 in DWARF 5, from 1 before (entry 0 empty).
  std::vector<std::string> file_paths_;
  // Per file_paths_ entry: SourceLocation::relative_path_. Shorter than file_paths_ if
  // the trailing entries took no compilation directory.
  std::vector<std::string> relative_paths_;
  // DWARF 2-4: the header's directory table, index 0 (the compilation directory) left
  // empty, for DW_LNE_define_file to place its file with.
  std::vector<std::string> directories_;
  std::vector<LineRow> rows_;
};

// Reads one value of a form, keeping a string or number and skipping anything else.
// Returns false for a form it cannot read.
inline bool ReadFormValue(ByteCursor& cursor, uint64_t form, uint8_t offset_size,
                          uint8_t address_size, const StringTableView& debug_str,
                          const StringTableView& debug_line_str, const Relocations* relocations,
                          std::string& out_string, uint64_t& out_number, bool& out_has_string,
                          bool& out_has_number) {
  out_has_string = false;
  out_has_number = false;
  switch (form) {
    case kDwFormString:
      out_has_string = cursor.String(out_string);
      return true;
    case kDwFormLineStrp:
    case kDwFormStrp: {
      // In an unlinked object the offset is the relocation's, not the bytes'.
      const uint64_t patched_at = cursor.Offset();
      uint64_t at = (offset_size == 8) ? cursor.U64() : cursor.U32();
      uint64_t relocated_at = 0;
      if (relocations != nullptr && relocations->Lookup(patched_at, relocated_at)) {
        at = relocated_at;
      }
      const StringTableView& table = (form == kDwFormLineStrp) ? debug_line_str : debug_str;
      // A missing string is not fatal; only this name is lost.
      out_has_string = table.Get(at, out_string);
      return true;
    }
    case kDwFormUdata:
      out_number = cursor.Uleb();
      out_has_number = true;
      return true;
    case kDwFormSdata:
      out_number = static_cast<uint64_t>(cursor.Sleb());
      out_has_number = true;
      return true;
    case kDwFormData1:
    case kDwFormFlag:
      out_number = cursor.U8();
      out_has_number = true;
      return true;
    case kDwFormData2:
      out_number = cursor.U16();
      out_has_number = true;
      return true;
    case kDwFormData4:
      out_number = cursor.U32();
      out_has_number = true;
      return true;
    case kDwFormData8:
      out_number = cursor.U64();
      out_has_number = true;
      return true;
    case kDwFormData16:  // An MD5 checksum, in practice
      cursor.Skip(16);
      return true;
    case kDwFormAddr:
      out_number = cursor.Address(address_size);
      out_has_number = true;
      return true;
    case kDwFormFlagPresent:
    case kDwFormImplicitConst:
      return true;  // No bytes in the entry at all
    case kDwFormBlock1:
      cursor.Skip(cursor.U8());
      return true;
    case kDwFormBlock2:
      cursor.Skip(cursor.U16());
      return true;
    case kDwFormBlock4:
      cursor.Skip(cursor.U32());
      return true;
    case kDwFormBlock:
      cursor.Skip(cursor.Uleb());
      return true;
    // Indexed strings need ".debug_info" for their base, so are not supported.
    case kDwFormStrx:
      (void)cursor.Uleb();
      return false;
    case kDwFormStrx1:
      cursor.Skip(1);
      return false;
    case kDwFormStrx2:
      cursor.Skip(2);
      return false;
    case kDwFormStrx3:
      cursor.Skip(3);
      return false;
    case kDwFormStrx4:
      cursor.Skip(4);
      return false;
    default:
      return false;
  }
}

// Whether a path is absolute, POSIX or Windows (with a drive letter, or a UNC path).
inline bool IsAbsolutePath(const std::string& path) {
  return !path.empty() &&
         (path[0] == '/' || path[0] == '\\' ||
          (path.size() > 2 && path[1] == ':' && (path[2] == '/' || path[2] == '\\')));
}

// Joins a directory and a file name.
inline std::string JoinPath(const std::string& directory, const std::string& name) {
  if (name.empty()) {
    return directory;
  }
  // An absolute name ignores the directory.
  if (IsAbsolutePath(name) || directory.empty()) {
    return name;
  }
  const char last = directory[directory.size() - 1];
  if (last == '/' || last == '\\') {
    return directory + name;
  }
  return directory + "/" + name;
}

// Parses the directory and file tables of a DWARF 2-4 header, each ended by an empty
// entry.
inline bool ReadLegacyFileTable(ByteCursor& cursor, LineUnit& unit) {
  std::vector<std::string>& directories = unit.directories_;
  directories.clear();
  // Index 0, the compilation directory, is not here: left empty.
  directories.push_back(std::string());
  for (;;) {
    std::string entry;
    if (!cursor.String(entry)) {
      return false;
    }
    if (entry.empty()) {
      break;
    }
    directories.push_back(std::move(entry));
  }

  // Files are numbered from 1; index 0 is a placeholder.
  unit.file_paths_.push_back(std::string());
  for (;;) {
    std::string name;
    if (!cursor.String(name)) {
      return false;
    }
    if (name.empty()) {
      break;
    }
    const uint64_t directory_index = cursor.Uleb();
    (void)cursor.Uleb();  // Modification time
    (void)cursor.Uleb();  // File length
    if (!cursor.Ok()) {
      return false;
    }
    const std::string& directory =
        (directory_index < directories.size()) ? directories[directory_index] : std::string();
    unit.file_paths_.push_back(JoinPath(directory, name));
  }
  return true;
}

// Parses the directory and file tables of a DWARF 5 header, each described by a list
// of (content type, form) pairs.
inline bool ReadDwarf5FileTable(ByteCursor& cursor, uint8_t offset_size, uint8_t address_size,
                                const StringTableView& debug_str,
                                const StringTableView& debug_line_str,
                                const Relocations* relocations, LineUnit& unit) {
  // Reads either table; only the file table uses a directory index.
  auto read_table = [&](bool is_file_table, std::vector<std::string>& out_paths,
                        const std::vector<std::string>* directories) -> bool {
    const uint8_t format_count = cursor.U8();
    std::vector<std::pair<uint64_t, uint64_t>> format;  // (content type, form)
    format.reserve(format_count);
    for (uint8_t i = 0; i < format_count; ++i) {
      const uint64_t content_type = cursor.Uleb();
      const uint64_t form = cursor.Uleb();
      if (!cursor.Ok()) {
        return false;
      }
      format.push_back({content_type, form});
    }

    const uint64_t entry_count = cursor.Uleb();
    if (!cursor.Ok()) {
      return false;
    }
    // Taken as malformed if larger than the bytes left, which bounds the reserve()
    // below. Only an entry of zero-size forms alone takes no byte, and none is useful.
    if (entry_count > cursor.Size() - cursor.Offset()) {
      return false;
    }
    out_paths.reserve(static_cast<size_t>(entry_count));

    for (uint64_t i = 0; i < entry_count; ++i) {
      std::string path;
      uint64_t directory_index = 0;
      for (const std::pair<uint64_t, uint64_t>& field : format) {
        std::string value_string;
        uint64_t value_number = 0;
        bool has_string = false;
        bool has_number = false;
        if (!ReadFormValue(cursor, field.second, offset_size, address_size, debug_str,
                           debug_line_str, relocations, value_string, value_number, has_string,
                           has_number)) {
          return false;
        }
        if (!cursor.Ok()) {
          return false;
        }
        if (field.first == kDwLnctPath && has_string) {
          path = std::move(value_string);
        } else if (field.first == kDwLnctDirectoryIndex && has_number) {
          directory_index = value_number;
        }
      }
      if (is_file_table && directories != nullptr) {
        // Directory 0 is the compilation directory, and every other relative directory,
        // and a file in it, is relative to it (DWARF 5 section 6.2.4).
        const bool in_table = directory_index != 0 && directory_index < directories->size();
        const std::string& directory = in_table ? (*directories)[directory_index] : std::string();
        const std::string relative = JoinPath(directory, path);
        const std::string compilation_directory =
            directories->empty() ? std::string() : (*directories)[0];
        std::string full = JoinPath(compilation_directory, relative);
        if (full != relative) {
          unit.relative_paths_.resize(out_paths.size());
          unit.relative_paths_.push_back(relative);
        }
        out_paths.push_back(std::move(full));
      } else {
        out_paths.push_back(std::move(path));
      }
    }
    return true;
  };

  std::vector<std::string> directories;
  if (!read_table(false, directories, nullptr)) {
    return false;
  }
  // Files are numbered from 0 in DWARF 5, so no placeholder.
  return read_table(true, unit.file_paths_, &directories);
}

// Runs one unit's line number program from cursor to program_end, the state machine
// of DWARF 5 section 6.2.5, op_index included (always 0 on Intel GPUs).
inline bool RunLineProgram(ByteCursor& cursor, uint64_t program_end, uint8_t address_size,
                           uint8_t minimum_instruction_length,
                           uint8_t maximum_operations_per_instruction, bool default_is_stmt,
                           int8_t line_base, uint8_t line_range, uint8_t opcode_base,
                           const std::vector<uint8_t>& standard_opcode_lengths,
                           const Relocations* relocations, LineUnit& unit) {
  struct State {
    uint64_t address_ = 0;
    uint32_t op_index_ = 0;
    uint64_t file_ = 1;
    uint32_t line_ = 1;
    uint32_t column_ = 0;
    bool is_stmt_ = false;
    bool end_sequence_ = false;
    // Not DWARF registers: see LineRow::address_source_ and section_delta_.
    uint64_t address_source_ = kNoOffset;
    uint64_t section_delta_ = 0;
    bool has_section_offset_ = false;
  };

  State state;
  state.is_stmt_ = default_is_stmt;
  // The file register starts at 1 in every version, even though DWARF 5 numbers the
  // table from 0 (section 6.2.2).

  auto reset = [&]() {
    state = State();
    state.is_stmt_ = default_is_stmt;
  };

  auto emit = [&]() {
    LineRow row;
    row.address_ = state.address_;
    row.file_ = state.file_;
    row.line_ = state.line_;
    row.column_ = state.column_;
    row.is_stmt_ = state.is_stmt_;
    row.end_sequence_ = state.end_sequence_;
    row.address_source_ = state.address_source_;
    row.section_delta_ = state.section_delta_;
    row.has_section_offset_ = state.has_section_offset_;
    unit.rows_.push_back(row);
  };

  const uint32_t max_ops =
      (maximum_operations_per_instruction == 0) ? 1 : maximum_operations_per_instruction;

  auto advance = [&](uint64_t operation_advance) {
    const uint64_t total = state.op_index_ + operation_advance;
    state.address_ += static_cast<uint64_t>(minimum_instruction_length) * (total / max_ops);
    state.op_index_ = static_cast<uint32_t>(total % max_ops);
  };

  while (cursor.Ok() && cursor.Offset() < program_end) {
    const uint8_t opcode = cursor.U8();
    if (!cursor.Ok()) {
      return false;
    }

    // A special opcode: advances the address and line, and emits a row.
    if (opcode_base != 0 && opcode >= opcode_base) {
      const uint8_t adjusted = static_cast<uint8_t>(opcode - opcode_base);
      if (line_range == 0) {
        return false;  // Would divide by zero; the header is malformed
      }
      advance(adjusted / line_range);
      const int64_t line_advance = line_base + static_cast<int64_t>(adjusted % line_range);
      const int64_t new_line = static_cast<int64_t>(state.line_) + line_advance;
      // Clamp a negative line rather than reject the table.
      state.line_ = (new_line < 0) ? 0 : static_cast<uint32_t>(new_line);
      emit();
      continue;
    }

    if (opcode == 0) {
      // An extended opcode, length-prefixed so an unknown one can be stepped over.
      const uint64_t length = cursor.Uleb();
      if (!cursor.Ok()) {
        return false;
      }
      // Checked before adding: a length from the file near 2^64 would wrap the sum to
      // an earlier offset, and seeking back to it would loop forever.
      if (length == 0 || cursor.Offset() > program_end ||
          length > program_end - cursor.Offset()) {
        return false;
      }
      const uint64_t after = cursor.Offset() + length;
      const uint8_t sub_opcode = cursor.U8();
      switch (sub_opcode) {
        case kDwLneEndSequence:
          state.end_sequence_ = true;
          emit();
          reset();
          break;
        case kDwLneSetAddress: {
          // The operand width is the length's, which may be narrower than
          // address_size.
          const uint64_t operand_size = length - 1;
          state.address_source_ = cursor.Offset();
          state.address_ =
              cursor.Address(static_cast<uint8_t>((operand_size > 8) ? address_size : operand_size));
          // In an unlinked object the address is the relocation's, not the bytes'. Kept
          // as a delta, for Build() to apply only if it holds for the whole table.
          uint64_t relocated = 0;
          state.has_section_offset_ =
              relocations != nullptr &&
              relocations->SectionOffset(state.address_source_, relocated);
          state.section_delta_ = state.has_section_offset_ ? relocated - state.address_ : 0;
          state.op_index_ = 0;
          break;
        }
        case kDwLneDefineFile: {
          // DWARF 4 and earlier could append to the file table mid-program.
          std::string name;
          if (!cursor.String(name)) {
            return false;
          }
          const uint64_t directory_index = cursor.Uleb();
          (void)cursor.Uleb();  // Modification time
          (void)cursor.Uleb();  // Length
          // Placed like a file of the header's table: directory 0, the compilation
          // directory, is joined later with the rest (KernelLineTable::Build()).
          const std::string& directory = (directory_index < unit.directories_.size())
                                             ? unit.directories_[directory_index]
                                             : std::string();
          unit.file_paths_.push_back(JoinPath(directory, name));
          break;
        }
        case kDwLneSetDiscriminator:
          (void)cursor.Uleb();
          break;
        default:
          break;  // Vendor extension: stepped over by its length
      }
      // The length decides where the next opcode is, not what was read.
      cursor.Seek(after);
      continue;
    }

    switch (opcode) {
      case kDwLnsCopy:
        emit();
        break;
      case kDwLnsAdvancePc:
        advance(cursor.Uleb());
        break;
      case kDwLnsAdvanceLine: {
        // The delta is from the file: clamp it first, so the sum cannot overflow, and
        // the result to the 32 bits a line has.
        constexpr int64_t kLimit = int64_t{1} << 32;
        const int64_t delta = std::clamp<int64_t>(cursor.Sleb(), -kLimit, kLimit);
        const int64_t new_line = static_cast<int64_t>(state.line_) + delta;
        state.line_ = static_cast<uint32_t>(std::clamp<int64_t>(new_line, 0, UINT32_MAX));
        break;
      }
      case kDwLnsSetFile:
        state.file_ = cursor.Uleb();
        break;
      case kDwLnsSetColumn:
        state.column_ = static_cast<uint32_t>(cursor.Uleb());
        break;
      case kDwLnsNegateStmt:
        state.is_stmt_ = !state.is_stmt_;
        break;
      case kDwLnsSetBasicBlock:
        break;  // Recorded by DWARF, not needed here
      case kDwLnsConstAddPc:
        // The address advance of special opcode 255, without a row.
        if (line_range == 0) {
          return false;
        }
        advance(static_cast<uint8_t>(255 - opcode_base) / line_range);
        break;
      case kDwLnsFixedAdvancePc:
        // A plain byte count; resets op_index.
        state.address_ += cursor.U16();
        state.op_index_ = 0;
        break;
      case kDwLnsSetPrologueEnd:
      case kDwLnsSetEpilogueBegin:
        break;  // Recorded by DWARF, not needed here
      case kDwLnsSetIsa:
        (void)cursor.Uleb();
        break;
      default: {
        // An unknown standard opcode: skip the operand count the header gives.
        const size_t index = opcode - 1u;
        if (index >= standard_opcode_lengths.size()) {
          return false;
        }
        for (uint8_t i = 0; i < standard_opcode_lengths[index]; ++i) {
          (void)cursor.Uleb();
        }
        break;
      }
    }
  }
  return cursor.Ok();
}

// Where one unit of ".debug_line" is, from its length field alone.
struct LineUnitExtent {
  uint64_t offset_ = 0;        // Where the unit starts, which relocations point into
  uint64_t end_ = 0;           // Where the next unit starts
  uint64_t header_start_ = 0;  // Just past the length field, where the version sits
  uint8_t offset_size_ = 4;    // The width of a DWARF offset in this unit, 4 or 8
};
// Reads the extent of the unit at cursor and leaves cursor at the next unit, so other
// kernels' units can be skipped cheaply. Returns false for a reserved length or one
// past the section, when there is no next unit.
inline bool ReadLineUnitExtent(ByteCursor& cursor, LineUnitExtent& out_extent) {
  out_extent = LineUnitExtent();
  out_extent.offset_ = cursor.Offset();

  // The initial length; 0xFFFFFFFF means 64-bit DWARF, other values from 0xFFFFFFF0
  // are reserved.
  uint64_t unit_length = cursor.U32();
  if (unit_length == 0xFFFFFFFFu) {
    unit_length = cursor.U64();
    out_extent.offset_size_ = 8;
  } else if (unit_length >= 0xFFFFFFF0u) {
    return false;
  }
  if (!cursor.Ok()) {
    return false;
  }
  out_extent.header_start_ = cursor.Offset();
  if (!Elf64RangeInBounds(out_extent.header_start_, unit_length, cursor.Size())) {
    return false;  // The unit claims to run past the section
  }
  out_extent.end_ = out_extent.header_start_ + unit_length;
  cursor.Seek(out_extent.end_);
  return true;
}

// Parses the ".debug_line" unit at cursor. Unless out_fatal is set, cursor is left at
// the next unit even if this one fails to parse.
inline bool ParseLineUnit(ByteCursor& cursor, const StringTableView& debug_str,
                          const StringTableView& debug_line_str, const Relocations* relocations,
                          LineUnit& out_unit, bool& out_fatal) {
  out_unit = LineUnit();
  LineUnitExtent extent;
  out_fatal = !ReadLineUnitExtent(cursor, extent);
  if (out_fatal) {
    return false;
  }
  out_unit.offset_ = extent.offset_;
  out_unit.end_ = extent.end_;
  const uint8_t offset_size = extent.offset_size_;
  // From here a failure is not fatal: cursor is already at the next unit.
  ByteCursor unit_cursor = cursor;
  unit_cursor.Seek(extent.header_start_);

  out_unit.version_ = unit_cursor.U16();
  if (!unit_cursor.Ok()) {
    return false;
  }
  // Only the known header layouts.
  if (out_unit.version_ < 2 || out_unit.version_ > 5) {
    return false;
  }

  uint8_t address_size = 8;
  if (out_unit.version_ >= 5) {
    address_size = unit_cursor.U8();
    const uint8_t segment_selector_size = unit_cursor.U8();
    // Segmented addresses are not supported.
    if (segment_selector_size != 0) {
      return false;
    }
  }

  const uint64_t header_length = (offset_size == 8) ? unit_cursor.U64() : unit_cursor.U32();
  if (!unit_cursor.Ok()) {
    return false;
  }
  // Where the program starts, which allows header fields this does not read.
  if (unit_cursor.Offset() > out_unit.end_ ||
      header_length > out_unit.end_ - unit_cursor.Offset()) {
    return false;  // Checked before adding, which a length near 2^64 would wrap
  }
  const uint64_t program_start = unit_cursor.Offset() + header_length;

  const uint8_t minimum_instruction_length = unit_cursor.U8();
  const uint8_t maximum_operations_per_instruction =
      (out_unit.version_ >= 4) ? unit_cursor.U8() : 1;
  const bool default_is_stmt = unit_cursor.U8() != 0;
  const int8_t line_base = unit_cursor.I8();
  const uint8_t line_range = unit_cursor.U8();
  const uint8_t opcode_base = unit_cursor.U8();
  if (!unit_cursor.Ok() || line_range == 0 || opcode_base == 0) {
    return false;
  }

  std::vector<uint8_t> standard_opcode_lengths;
  standard_opcode_lengths.reserve(opcode_base - 1u);
  for (uint8_t i = 1; i < opcode_base; ++i) {
    standard_opcode_lengths.push_back(unit_cursor.U8());
  }
  if (!unit_cursor.Ok()) {
    return false;
  }

  const bool tables_read =
      (out_unit.version_ >= 5)
          ? ReadDwarf5FileTable(unit_cursor, offset_size, address_size, debug_str, debug_line_str,
                                relocations, out_unit)
          : ReadLegacyFileTable(unit_cursor, out_unit);
  // A bad file table still leaves the rows useful, with lines but no names.
  (void)tables_read;

  unit_cursor.Seek(program_start);
  if (!unit_cursor.Ok()) {
    return false;
  }
  return RunLineProgram(unit_cursor, out_unit.end_, address_size, minimum_instruction_length,
                        maximum_operations_per_instruction, default_is_stmt, line_base, line_range,
                        opcode_base, standard_opcode_lengths, relocations, out_unit);
}

// ---------------------------------------------------------------------------
// The compilation directory (".debug_info")
// ---------------------------------------------------------------------------
//
// A DWARF 2-4 line table leaves the compilation directory out: its directory 0, and
// any relative directory, mean the compile unit's DW_AT_comp_dir. IGC names a kernel's
// main source file that way (file "gemm.cl" in directory 0), so without it the file is
// reported by its bare name and cannot be found again. Only the compile unit's own
// entry is decoded: its abbreviation, then its attributes up to the two needed.

// Passed as CollectRelocations' text_index when no relocation is to name a kernel.
constexpr uint32_t kNoTextSection = ~static_cast<uint32_t>(0);

// Reads a section offset or other 4- or 8-byte value at cursor, taking the relocation
// patched there, if any, over the bytes: an unlinked ZeBin leaves them 0.
inline uint64_t ReadRelocatedValue(ByteCursor& cursor, uint8_t size,
                                   const Relocations& relocations) {
  const uint64_t patched_at = cursor.Offset();
  uint64_t value = (size == 8) ? cursor.U64() : cursor.U32();
  uint64_t relocated = 0;
  if (relocations.Lookup(patched_at, relocated)) {
    value = relocated;
  }
  return value;
}

// Reads one attribute value of a debugging information entry: the forms an entry may
// use and a file table entry may not, then ReadFormValue for the rest.
inline bool ReadInfoFormValue(ByteCursor& cursor, uint64_t form, uint16_t version,
                              uint8_t offset_size, uint8_t address_size,
                              const StringTableView& debug_str, const Relocations& relocations,
                              std::string& out_string, uint64_t& out_number, bool& out_has_string,
                              bool& out_has_number) {
  out_has_string = false;
  out_has_number = false;
  if (form == kDwFormIndirect) {
    form = cursor.Uleb();
    if (form == kDwFormIndirect) {
      return false;  // Never nested in valid DWARF; refused rather than recursed into
    }
  }
  switch (form) {
    case kDwFormSecOffset:  // DW_AT_stmt_list in DWARF 4
      out_number = ReadRelocatedValue(cursor, offset_size, relocations);
      out_has_number = cursor.Ok();
      return true;
    case kDwFormData4:  // DW_AT_stmt_list in DWARF 2 and 3
    case kDwFormData8:
      out_number = ReadRelocatedValue(cursor, (form == kDwFormData8) ? 8 : 4, relocations);
      out_has_number = cursor.Ok();
      return true;
    case kDwFormRefAddr:  // The address size in DWARF 2, the offset size after
      cursor.Skip((version <= 2) ? address_size : offset_size);
      return true;
    case kDwFormRef1:
      cursor.Skip(1);
      return true;
    case kDwFormRef2:
      cursor.Skip(2);
      return true;
    case kDwFormRef4:
      cursor.Skip(4);
      return true;
    case kDwFormRef8:
    case kDwFormRefSig8:
      cursor.Skip(8);
      return true;
    case kDwFormRefUdata:
      (void)cursor.Uleb();
      return true;
    case kDwFormExprloc:
      cursor.Skip(cursor.Uleb());
      return true;
    case kDwFormGnuAddrIndex:
    case kDwFormGnuStrIndex:
      (void)cursor.Uleb();  // An index into tables this does not read
      return true;
    case kDwFormGnuRefAlt:
    case kDwFormGnuStrpAlt:
      cursor.Skip(offset_size);  // An offset into a supplementary file, not this one
      return true;
    default:
      return ReadFormValue(cursor, form, offset_size, address_size, debug_str, StringTableView(),
                           &relocations, out_string, out_number, out_has_string, out_has_number);
  }
}

// Finds abbreviation code in the ".debug_abbrev" table at offset: its tag and its
// (attribute, form) list. False if the table ends, or breaks, before it.
inline bool FindAbbreviation(const Elf64Section& debug_abbrev, uint64_t offset, uint64_t code,
                             uint64_t& out_tag,
                             std::vector<std::pair<uint64_t, uint64_t>>& out_specs) {
  ByteCursor cursor(debug_abbrev.data_, debug_abbrev.size_);
  cursor.Seek(offset);
  while (cursor.Ok()) {
    const uint64_t entry_code = cursor.Uleb();
    if (!cursor.Ok() || entry_code == 0) {
      return false;  // The end of this unit's table
    }
    out_tag = cursor.Uleb();
    (void)cursor.U8();  // DW_CHILDREN_yes or _no
    out_specs.clear();
    for (;;) {
      const uint64_t attribute = cursor.Uleb();
      const uint64_t form = cursor.Uleb();
      if (!cursor.Ok()) {
        return false;
      }
      if (attribute == 0 && form == 0) {
        break;
      }
      if (form == kDwFormImplicitConst) {
        (void)cursor.Sleb();  // The value lives here, not in the entry
      }
      out_specs.push_back({attribute, form});
    }
    if (entry_code == code) {
      return true;
    }
  }
  return false;
}

// The DW_AT_comp_dir of every DWARF 2-4 compile unit of a module binary, keyed by where
// its line table starts in ".debug_line". A module's kernels share it: Load() walks
// ".debug_info" once, on the first kernel's KernelLineTable::Build(), so the cost does
// not grow with the square of the kernel count (IGC emits a unit per kernel).
struct CompilationDirectories {
  bool loaded_ = false;
  std::map<uint64_t, std::string> by_line_offset_;

  // Reads the directories of the binary whose sections are given, once.
  void Load(const std::vector<Elf64Section>& sections, const StringTableView& debug_str) {
    if (loaded_) {
      return;
    }
    loaded_ = true;
    ReadAll(sections, debug_str);
  }

  // The directory of the unit whose line table starts at line_offset, or nullptr.
  const std::string* Find(uint64_t line_offset) const {
    const auto it = by_line_offset_.find(line_offset);
    return (it == by_line_offset_.end()) ? nullptr : &it->second;
  }

 private:
  void ReadAll(const std::vector<Elf64Section>& sections, const StringTableView& debug_str) {
    const int64_t info_index = FindElf64Section(sections, ".debug_info");
    const int64_t abbrev_index = FindElf64Section(sections, ".debug_abbrev");
    if (info_index < 0 || abbrev_index < 0) {
      return;
    }
    const Elf64Section& debug_info = sections[info_index];
    const Elf64Section& debug_abbrev = sections[abbrev_index];
    if (debug_info.data_ == nullptr || debug_abbrev.data_ == nullptr) {
      return;
    }
    Relocations relocations;
    CollectRelocations(sections, static_cast<uint32_t>(info_index), kNoTextSection,
                       std::string(), debug_info, relocations);

    std::vector<std::pair<uint64_t, uint64_t>> specs;
    ByteCursor cursor(debug_info.data_, debug_info.size_);
    while (!cursor.Done()) {
      // A unit of ".debug_info" opens with the same initial length as one of ".debug_line".
      LineUnitExtent extent;
      if (!ReadLineUnitExtent(cursor, extent)) {
        return;  // No next unit to go on to
      }
      // Bounded by the unit, so an entry that runs past it fails instead of reading on.
      ByteCursor unit(debug_info.data_, extent.end_);
      unit.Seek(extent.header_start_);
      const uint16_t version = unit.U16();
      if (!unit.Ok() || version < 2 || version > 4) {
        continue;  // DWARF 5 line tables carry the directory themselves
      }
      const uint64_t abbrev_offset = ReadRelocatedValue(unit, extent.offset_size_, relocations);
      const uint8_t address_size = unit.U8();
      const uint64_t code = unit.Uleb();
      uint64_t tag = 0;
      if (!unit.Ok() || code == 0 ||
          !FindAbbreviation(debug_abbrev, abbrev_offset, code, tag, specs) ||
          tag != kDwTagCompileUnit) {
        continue;
      }

      bool has_line_offset = false;
      uint64_t line_offset = 0;
      std::string directory;
      for (const std::pair<uint64_t, uint64_t>& spec : specs) {
        std::string text;
        uint64_t number = 0;
        bool has_string = false;
        bool has_number = false;
        if (!ReadInfoFormValue(unit, spec.second, version, extent.offset_size_, address_size,
                               debug_str, relocations, text, number, has_string, has_number) ||
            !unit.Ok()) {
          break;  // A form it cannot size: the attributes after it cannot be found
        }
        if (spec.first == kDwAtStmtList && has_number) {
          line_offset = number;
          has_line_offset = true;
        } else if (spec.first == kDwAtCompDir && has_string) {
          directory = std::move(text);
        }
      }
      if (has_line_offset && !directory.empty()) {
        // The first unit wins if two claim one line table.
        by_line_offset_.insert({line_offset, std::move(directory)});
      }
    }
  }
};

// ---------------------------------------------------------------------------
// The public interface
// ---------------------------------------------------------------------------

// One kernel's line table. Build() does the parsing, once; Resolve() is a binary
// search.
class KernelLineTable {
 public:
  // binary/binary_size is the module binary; kernel_name is the mangled name.
  // directories, if given, is the module's, shared by its kernels' tables; it must
  // only ever be used with this binary. Returns false, with a "[WARNING] ..." on
  // std::cerr naming the kernel, if there is no line information for it (e.g. built
  // without -g).
  bool Build(const uint8_t* binary, size_t binary_size, const std::string& kernel_name,
             CompilationDirectories* directories = nullptr) {
    rows_.clear();
    file_paths_.clear();
    relative_paths_.clear();
    spans_.clear();
    kernel_base_ = 0;

    auto fail = [&kernel_name](const std::string& message) {
      std::cerr << "[WARNING] No source lines for kernel " << kernel_name << ": " << message
                << std::endl;
      return false;
    };

    if (kernel_name.empty()) {
      // Not through fail(): there is no name to print.
      std::cerr << "[WARNING] No source lines for a kernel: no kernel name to look up" << std::endl;
      return false;
    }
    std::vector<Elf64Section> sections;
    if (ReadElf64Sections(binary, binary_size, sections) != Elf64Status::kOk) {
      // ReadElf64Sections() has already reported why.
      return false;
    }

    const int64_t debug_line_index = FindElf64Section(sections, ".debug_line");
    if (debug_line_index < 0 || sections[debug_line_index].size_ == 0) {
      return fail("module binary has no line number information (built without -g?)");
    }
    const Elf64Section& debug_line = sections[debug_line_index];
    // Present but outside the binary, e.g. truncated.
    if (debug_line.data_ == nullptr) {
      return fail("line number information lies outside the module binary");
    }

    StringTableView debug_str;
    const int64_t debug_str_index = FindElf64Section(sections, ".debug_str");
    if (debug_str_index >= 0) {
      debug_str.data_ = sections[debug_str_index].data_;
      debug_str.size_ = sections[debug_str_index].size_;
    }
    StringTableView debug_line_str;
    const int64_t debug_line_str_index = FindElf64Section(sections, ".debug_line_str");
    if (debug_line_str_index >= 0) {
      debug_line_str.data_ = sections[debug_line_str_index].data_;
      debug_line_str.size_ = sections[debug_line_str_index].size_;
    }

    // The kernel's unit is the one its ".text." relocations point into; without them,
    // only a sole usable unit. The section must exist, or the sole-unit case would
    // answer from another kernel's table.
    const std::string text_section_name = Elf64KernelTextSectionName(kernel_name);
    const int64_t text_index = FindElf64Section(sections, text_section_name);
    if (text_index < 0) {
      return fail("module binary holds no section for this kernel");
    }
    Relocations relocations;
    CollectRelocations(sections, static_cast<uint32_t>(debug_line_index),
                       static_cast<uint32_t>(text_index), text_section_name, debug_line,
                       relocations);
    const bool relocated = !relocations.offsets_.empty();

    // With relocations, units they do not point into are skipped unparsed. Without,
    // every unit is parsed to find whether exactly one is usable.
    LineUnit chosen;
    size_t usable = 0;  // Units that could be this kernel's and produced rows
    ByteCursor cursor(debug_line.data_, debug_line.size_);
    while (!cursor.Done()) {
      LineUnitExtent extent;
      if (!ReadLineUnitExtent(cursor, extent)) {
        break;  // The section's own structure is broken; there is no next unit
      }
      if (relocated && !relocations.NamesRange(extent.offset_, extent.end_)) {
        continue;  // Nothing in this unit refers to the kernel, so it is another's
      }

      // From the unit's start; the outer cursor stays at the next unit.
      ByteCursor unit_cursor(debug_line.data_, debug_line.size_);
      unit_cursor.Seek(extent.offset_);
      LineUnit unit;
      bool fatal = false;  // Cannot fire: the extent above read the same length field
      if (!ParseLineUnit(unit_cursor, debug_str, debug_line_str, &relocations, unit, fatal) ||
          unit.rows_.empty()) {
        continue;
      }

      ++usable;
      if (usable > 1) {
        break;  // Nothing named a unit and more than one could be it: ambiguous
      }
      chosen = std::move(unit);
      if (relocated) {
        break;  // A relocation names this unit; no later one can displace it
      }
    }
    if (usable != 1) {
      // To say why, check whether any unit at all is usable, skipped ones included.
      bool any_usable = usable > 0;
      ByteCursor rescan(debug_line.data_, debug_line.size_);
      while (!any_usable && !rescan.Done()) {
        LineUnit unit;
        bool fatal = false;
        if (ParseLineUnit(rescan, debug_str, debug_line_str, &relocations, unit, fatal)) {
          any_usable = !unit.rows_.empty();
        }
        if (fatal) {
          break;
        }
      }
      if (!any_usable) {
        return fail("line number information holds no usable line table");
      }
      return fail((relocated && usable == 0) ? "this kernel's line table is unusable"
                                             : "cannot tell which line table belongs to this kernel");
    }

    file_paths_ = std::move(chosen.file_paths_);
    relative_paths_ = std::move(chosen.relative_paths_);
    // A DWARF 2-4 file is relative to the compile unit's directory unless absolute
    // (JoinPath keeps an absolute one as it is). DWARF 5 lists that directory itself.
    if (chosen.version_ < 5) {
      CompilationDirectories local;
      CompilationDirectories& module_directories = (directories != nullptr) ? *directories : local;
      module_directories.Load(sections, debug_str);
      if (const std::string* directory = module_directories.Find(chosen.offset_)) {
        relative_paths_.resize(file_paths_.size());
        for (size_t i = 0; i < file_paths_.size(); ++i) {
          std::string joined = JoinPath(*directory, file_paths_[i]);
          if (!file_paths_[i].empty() && joined != file_paths_[i]) {
            relative_paths_[i] = std::move(file_paths_[i]);
            file_paths_[i] = std::move(joined);
          }
        }
      }
    }

    // Keep only the kernel's sequences, for a producer that puts several functions'
    // sequences, overlapping at address 0, in one unit.
    for (const LineRow& row : chosen.rows_) {
      if (row.address_source_ != kNoOffset && relocations.Names(row.address_source_)) {
        rows_.push_back(row);
      }
    }
    // Anchor at the relocations if every kept row's sequence has a section-relative one
    // and the code they describe fits in the section. Otherwise the relocations are not
    // understood, and the lowest-address rule below is the safer guess.
    bool section_relative = !rows_.empty();
    const uint64_t section_size = sections[text_index].size_;
    for (const LineRow& row : rows_) {
      if (!row.has_section_offset_ || row.address_ + row.section_delta_ > section_size) {
        section_relative = false;
        break;
      }
    }
    if (section_relative) {
      for (LineRow& row : rows_) {
        row.address_ += row.section_delta_;
      }
    }
    // No sequence matched, but the unit is still this kernel's: keep all its rows.
    if (rows_.empty()) {
      rows_ = std::move(chosen.rows_);
    }

    // Otherwise offsets are relative to the lowest address, taken as the kernel's
    // entry, whether the binary is linked or not.
    if (!section_relative) {
      bool have_base = false;
      for (const LineRow& row : rows_) {
        if (!have_base || row.address_ < kernel_base_) {
          kernel_base_ = row.address_;
          have_base = true;
        }
      }
    }

    BuildIndex();
    return true;
  }

  // The source of the instruction at instruction_offset. On success sets every field
  // of out_location; returns false, leaving it untouched, if no row covers the offset.
  bool Resolve(uint64_t instruction_offset, SourceLocation& out_location) const {
    if (spans_.empty()) {
      return false;
    }
    const uint64_t target = kernel_base_ + instruction_offset;

    // The last span starting at or before the target.
    const auto it = std::upper_bound(spans_.begin(), spans_.end(), target,
                                     [](uint64_t at, const Span& span) {
                                       return at < span.address_;
                                     });
    if (it == spans_.begin()) {
      return false;
    }
    const size_t winner = (it - 1)->row_;
    if (winner == kNoRow) {
      return false;  // A gap between sequences, or past the last of them
    }
    const LineRow* best = &rows_[winner];
    const uint64_t best_end = rows_[winner + 1].address_;

    // Cleared, since it is the one field not always written; keeps the buffer.
    out_location.file_path_.clear();
    out_location.relative_path_.clear();
    out_location.line_ = best->line_;
    out_location.column_ = best->column_;
    out_location.is_statement_ = best->is_stmt_;
    out_location.range_offset_ = best->address_ - kernel_base_;
    out_location.range_size_ = best_end - best->address_;
    if (best->file_ < file_paths_.size()) {
      out_location.file_path_ = file_paths_[static_cast<size_t>(best->file_)];
    }
    if (best->file_ < relative_paths_.size()) {
      out_location.relative_path_ = relative_paths_[static_cast<size_t>(best->file_)];
    }
    return true;
  }

  // Every range the table maps, ascending and unique by range_offset_: what Resolve()
  // returns for each row start, so shadowed rows are left out. Returns false, with
  // out_locations empty, if there are none.
  bool ResolveAll(std::vector<SourceLocation>& out_locations) const {
    out_locations.clear();
    if (rows_.empty()) {
      return false;
    }

    // The unique row starts.
    std::vector<uint64_t> starts;
    starts.reserve(rows_.size());
    for (const LineRow& row : rows_) {
      if (row.end_sequence_) {
        continue;  // Closes a sequence; describes no instruction
      }
      if (row.address_ < kernel_base_) {
        continue;  // Cannot happen: the base is the lowest address
      }
      starts.push_back(row.address_ - kernel_base_);
    }
    std::sort(starts.begin(), starts.end());
    starts.erase(std::unique(starts.begin(), starts.end()), starts.end());

    for (uint64_t start : starts) {
      SourceLocation location;
      if (!Resolve(start, location)) {
        continue;  // A row whose range is empty, so it covers no instruction
      }
      out_locations.push_back(location);
    }

    // Two starts can resolve to one range, and not always in order, so sort and
    // deduplicate the answers.
    std::sort(out_locations.begin(), out_locations.end(),
              [](const SourceLocation& a, const SourceLocation& b) {
                return a.range_offset_ < b.range_offset_;
              });
    out_locations.erase(std::unique(out_locations.begin(), out_locations.end(),
                                    [](const SourceLocation& a, const SourceLocation& b) {
                                      return a.range_offset_ == b.range_offset_;
                                    }),
                        out_locations.end());
    return !out_locations.empty();
  }

 private:
  // A span's row_ when no row covers it.
  static constexpr size_t kNoRow = static_cast<size_t>(-1);

  // Addresses from address_ to the next span's, all answered by one row.
  struct Span {
    uint64_t address_ = 0;
    // Never the last row, so rows_[row_ + 1] is where the row's own range ends.
    size_t row_ = kNoRow;
  };

  // Builds spans_ by flattening overlapping row ranges, so Resolve() can binary
  // search. A span reports its row's whole range, not just the span.
  void BuildIndex() {
    spans_.clear();

    // Where a row's range opens and closes.
    struct Event {
      uint64_t at_ = 0;
      bool open_ = false;
      size_t row_ = 0;
    };
    std::vector<Event> events;
    events.reserve(rows_.size() * 2);
    for (size_t i = 0; i + 1 < rows_.size(); ++i) {
      const LineRow& row = rows_[i];
      if (row.end_sequence_) {
        continue;  // Closes a sequence; describes no instruction
      }
      const uint64_t end = rows_[i + 1].address_;
      if (end <= row.address_) {
        continue;  // An empty range, or the start of the next sequence
      }
      events.push_back(Event{row.address_, true, i});
      events.push_back(Event{end, false, i});
    }
    if (events.empty()) {
      return;
    }

    // By address, closes before opens: a range does not cover its end.
    std::sort(events.begin(), events.end(), [](const Event& a, const Event& b) {
      if (a.at_ != b.at_) {
        return a.at_ < b.at_;
      }
      return static_cast<int>(a.open_) < static_cast<int>(b.open_);
    });

    // Sweep, keeping the rows covering the point; the last row wins, as in a debugger.
    std::set<size_t> active;
    for (size_t i = 0; i < events.size();) {
      const uint64_t at = events[i].at_;
      for (; i < events.size() && events[i].at_ == at; ++i) {
        if (events[i].open_) {
          active.insert(events[i].row_);
        } else {
          active.erase(events[i].row_);
        }
      }
      const size_t winner = active.empty() ? kNoRow : *active.rbegin();
      // A span per change of answer; a gap is a kNoRow span.
      if (spans_.empty() || spans_.back().row_ != winner) {
        spans_.push_back(Span{at, winner});
      }
    }
  }

  std::vector<LineRow> rows_;
  std::vector<std::string> file_paths_;
  std::vector<std::string> relative_paths_;  // Per file_paths_ entry; see SourceLocation
  std::vector<Span> spans_;
  uint64_t kernel_base_ = 0;
};

// One kernel's whole mapping, as KernelLineTable::ResolveAll() returns it. Returns
// false, with out_locations empty and a "[WARNING] ..." on std::cerr, if the table
// cannot be built or maps nothing.
// directories, if given, is the module's (see KernelLineTable::Build()).
inline bool ResolveAllKernelInstructions(const uint8_t* binary, size_t binary_size,
                                         const std::string& kernel_name,
                                         std::vector<SourceLocation>& out_locations,
                                         CompilationDirectories* directories = nullptr) {
  out_locations.clear();
  KernelLineTable table;
  if (!table.Build(binary, binary_size, kernel_name, directories)) {
    return false;
  }
  if (!table.ResolveAll(out_locations)) {
    std::cerr << "[WARNING] No source lines for kernel " << kernel_name
              << ": the kernel's line table covers no instruction offset" << std::endl;
    return false;
  }
  return true;
}

// The location in ResolveAllKernelInstructions()'s output covering offset, or nullptr:
// the last entry starting at or below it, if its range covers it. Where entries
// overlap, the later one wins.
inline const SourceLocation* FindSourceLocation(
    const std::vector<SourceLocation>& locations, uint64_t offset) {
  const auto above = std::upper_bound(locations.begin(), locations.end(), offset,
                                      [](uint64_t value, const SourceLocation& location) {
                                        return value < location.range_offset_;
                                      });
  if (above == locations.begin()) {
    return nullptr;  // Below the first range
  }
  const SourceLocation& candidate = *(above - 1);
  if (offset - candidate.range_offset_ >= candidate.range_size_) {
    return nullptr;  // In a gap, or past the end of the last range
  }
  return &candidate;
}

#endif  // VTUNE_LITE_UTILS_SOURCE_RESOLVER_H_
