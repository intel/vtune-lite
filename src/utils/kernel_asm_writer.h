//==============================================================
// Copyright (C) Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================
//
// Kernel Assembly Writer
//
// Turns the .kprops records and module binaries in VTUNE_LITE_DataDir into one .asm file per
// kernel. Runs in vtune-lite after the run (stall sampling and --capture-assembly); the
// injected library carries no IGA, so it must not include this header.

#ifndef VTUNE_LITE_UTILS_KERNEL_ASM_WRITER_H_
#define VTUNE_LITE_UTILS_KERNEL_ASM_WRITER_H_

#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

#include "kernel_disassembler.h"
#include "kernel_extractor.h"
#include "logger_factory.h"
#include "source_resolver.h"
#include "utils/utils.h"
#include "utils_ze.h"

// 0: mangled name, which names the kernel's ".text.<mangled name>" section
// 1: kernel command id
// 2: code size (extent) of the section, 0 until the section is found
// 3: assembly listing
// 4: source locations of the instructions
// 5: view of the kernel's bytes in ModuleProps::native_binary_
// 6: defs and uses read from the listing
// 7: IGA refused to disassemble the kernel, so it is not retried
// 8: the module's shared functions the kernel calls, directly or not, as indices into
//    ModuleProps::shared_functions_ (kernel_extractor.h); empty if none. Stall sampling
//    only (ZeMetricProfiler::PrepareKernel()).
using KernelProps = std::tuple<std::string, uint64_t, uint64_t, std::string,
                               std::vector<SourceLocation>, KernelBinaryView, DefsAndUses,
                               bool, std::vector<size_t>>;

// native_binary_ is read once and shared by the module's kernels. kernels_ is keyed by
// base address for stall sampling, by kernel command id for DumpKernelAssembly().
struct ModuleProps {
  bool native_binary_loaded_ = false;
  std::vector<uint8_t> native_binary_;
  std::map<uint64_t, KernelProps> kernels_;

  // Stall sampling only. The base address of the module's shared functions
  // (kSharedFunctionsKernelName, recorded like a kernel), or 0 if it has none. Modules
  // without them do none of the shared-function work.
  uint64_t shared_functions_base_ = 0;
  // Read once, on first use, by ZeMetricProfiler::ModuleSharedFunctions(): the binary's
  // sections (views into native_binary_, which is never modified once read) and its
  // shared functions.
  bool shared_functions_loaded_ = false;
  std::vector<Elf64Section> sections_;
  SharedFunctions shared_functions_;

  // The compile units' directories in native_binary_, read on the first kernel's
  // DisassembleKernel() and reused by the rest (source_resolver.h).
  CompilationDirectories compilation_directories_;
};

// One device's modules, keyed by (module id, pid): module ids are unique only per process.
using DeviceModuleProps = std::map<std::pair<uint32_t, uint32_t>, ModuleProps>;

// One .kprops record, as the collectors write it at kernel create, one field per line.
// The pid is in the file name. module_id_ 0: no binary; base_addr_ 0 unless stall sampling.
struct KernelPropsRecord {
  std::string name_;  // mangled, without the quotes it is written with
  uint64_t base_addr_ = 0;
  uint64_t kernel_id_ = 0;  // kernel command id
  uint32_t module_id_ = 0;
};

// Reads the next record of a .kprops file. False at the end of the file or on a truncated
// last record (abnormal exit), which is dropped. Numbers that do not parse read as 0.
inline bool ReadKernelPropsRecord(std::istream& in, KernelPropsRecord& record) {
  std::string field[4];
  for (std::string& line : field) {
    if (!std::getline(in, line)) {
      return false;
    }
  }
  record.name_ = field[0];
  if (record.name_.size() >= 2 && record.name_.front() == '"' && record.name_.back() == '"') {
    record.name_ = record.name_.substr(1, record.name_.size() - 2);
  }
  // strtoull: an address needs 64 bits, and long is 32-bit on Windows.
  record.base_addr_ = std::strtoull(field[1].c_str(), nullptr, 0);
  record.kernel_id_ = std::strtoull(field[2].c_str(), nullptr, 0);
  record.module_id_ = static_cast<uint32_t>(std::strtoul(field[3].c_str(), nullptr, 0));
  return true;
}

// A KernelProps with only the name and id set; the rest is filled from the module binary.
inline KernelProps MakeKernelProps(std::string name, uint64_t kernel_id) {
  return std::make_tuple(std::move(name), kernel_id, uint64_t{0}, std::string(),
                         std::vector<SourceLocation>(), KernelBinaryView(), DefsAndUses(),
                         false, std::vector<size_t>());
}

// The module's binary, read from data_dir on first use and cached. Empty if the file is
// missing or truncated.
inline const std::vector<uint8_t>& GetModuleBinary(const LoggerFactory* logger_factory,
                                                   const std::string& data_dir,
                                                   DeviceModuleProps::value_type& entry) {
  ModuleProps& module = entry.second;
  if (module.native_binary_loaded_) {
    return module.native_binary_;
  }

  // Named as WriteOutModuleNativeBinary() (utils_ze.h) wrote it.
  const std::string path =
      data_dir + "/" +
      logger_factory->GetModuleBinaryFileName(/* pid = */ entry.first.second,
                                              /* module_id = */ entry.first.first);
  if (!ReadBackModuleNativeBinary(path, module.native_binary_)) {
    // Discard a partial read.
    module.native_binary_.clear();
  }

  // Set even on failure, so a missing binary is not looked for again.
  module.native_binary_loaded_ = true;
  return module.native_binary_;
}

// Fills the kernel's ISA view (5) and extent (2). False if there is no binary or section.
inline bool FindKernelBinary(const std::vector<uint8_t>& binary, KernelProps& props) {
  if (binary.empty() ||
      !GetKernelBinary(binary.data(), binary.size(), std::get<0>(props), std::get<5>(props))) {
    return false;
  }
  std::get<2>(props) = std::get<5>(props).Size();
  return true;
}

// Resolves source locations (4), disassembles (3) and parses defs (6); needs the ISA (5).
// If IGA refuses, the kernel is marked (7) so it is not retried; locations are kept.
// directories is the module's ModuleProps::compilation_directories_ (nullptr: read for
// this kernel alone).
inline void DisassembleKernel(const std::vector<uint8_t>& binary, uint32_t pid,
                              KernelProps& props,
                              CompilationDirectories* directories = nullptr) {
  // Source locations from the module's line information; none without -g.
  if (!ResolveAllKernelInstructions(binary.data(), binary.size(), std::get<0>(props),
                                    std::get<4>(props), directories)) {
    std::get<4>(props).clear();
  }

  // With defs (each instruction names the instructions producing its inputs), without
  // register-level deps; see DisassembleKernelInstructions() for costs.
  if (DisassembleKernelInstructions(std::get<5>(props), std::get<3>(props),
                                    /* with_deps = */ false,
                                    /* with_defs = */ true)) {
    // Parse the listing's defs into records looked up by offset.
    ConstructDefsAndUses(std::get<3>(props), std::get<6>(props));
  } else {
    std::get<3>(props).clear();
    std::get<7>(props) = true;
    std::cerr << "[ERROR] Unable to disassemble kernel "
              << utils::Demangle(std::get<0>(props).c_str()) << " of process " << pid
              << std::endl;
  }
}

// Writes <device>.<pid>.<kernel id>.asm to disasm_dir: listing, source locations, defs.
// prologue goes after the header and epilogue at the end; stall sampling uses them for
// shared functions (ZeMetricProfiler::FormatSharedCalls() and FormatSharedFunctions()).
inline bool WriteOutKernelAssembly(const LoggerFactory* logger_factory,
                                   const std::string& disasm_dir, int32_t device_id,
                                   uint32_t pid, const KernelProps& props,
                                   const std::string& prologue = std::string(),
                                   const std::string& epilogue = std::string()) {
  const uint64_t kernel_id = std::get<1>(props);
  const std::string& kname = std::get<0>(props);
  const std::string& disassembly = std::get<3>(props);
  const std::vector<SourceLocation>& locations = std::get<4>(props);
  const KernelBinaryView& isa = std::get<5>(props);
  const DefsAndUses& defs = std::get<6>(props);

  const std::string path =
      logger_factory->GetDisasmFileName(disasm_dir, device_id, pid, kernel_id, "asm");
  std::ofstream file(path, std::ios::out | std::ios::trunc);
  if (!file.is_open()) {
    std::cerr << "[ERROR] Failed to open file for writing: " << path << std::endl;
    return false;
  }

  file << "// Kernel: " << utils::Demangle(kname.c_str()) << "\n";
  file << "// Mangled name: " << kname << "\n";
  file << "// Device #" << device_id << ", pid " << pid << ", kernel id " << kernel_id
       << "\n";
  file << "// ISA: " << isa.size_ << " bytes of code in section " << isa.section_name_
       << "\n\n";

  // Shared functions this kernel calls, or those the void program holds.
  if (!prologue.empty()) {
    file << prologue << "\n";
  }

  // Empty when IGA refused the kernel, which it has already said.
  file << "// Assembly\n";
  if (disassembly.empty()) {
    file << "// None\n";
  } else {
    file << disassembly;
    if (disassembly.back() != '\n') {
      file << "\n";
    }
  }

  // By kernel offset, matching the report's Offset column. None without -g.
  file << "\n// Source locations, by offset in the kernel:\n";
  if (locations.empty()) {
    file << "// None\n";
  }
  for (const SourceLocation& location : locations) {
    // Line 0 (no statement) prints as NA; a column of 0 is omitted.
    file << "// " << std::hex << location.range_offset_ << "-"
         << (location.range_offset_ + location.range_size_) << std::dec << " "
         << (location.file_path_.empty() ? "NA" : location.file_path_) << ":";
    if (location.line_ == 0) {
      file << "NA";
    } else {
      file << location.line_;
    }
    if (location.column_ != 0) {
      file << ":" << location.column_;
    }
    if (!location.is_statement_) {
      file << " [not a statement]";
    }
    file << "\n";
  }

  // "<offset> #<id> <- <offset> #<id>{<registers>}, ...": each instruction and the
  // producers of its inputs. A live-in is "IN", a producer with no offset "NA".
  file << "\n// Defs, by offset in the kernel:\n";
  if (defs.Empty()) {
    file << "// None\n";
  }
  for (const UsedBy& instruction : defs.instructions_) {
    file << "// " << std::hex << instruction.offset_ << std::dec << " #" << instruction.id_;
    const char* separator = " <- ";
    for (const DefinedBy& def : instruction.defs_) {
      file << separator;
      separator = ", ";
      if (def.live_in_) {
        file << "IN";
      } else if (def.offset_ == kNoInstructionOffset) {
        file << "NA #" << def.id_;
      } else {
        file << std::hex << def.offset_ << std::dec << " #" << def.id_;
      }
      file << "{" << def.registers_ << "}";
    }
    file << "\n";
  }

  // The instructions of the shared functions this kernel calls.
  file << epilogue;

  // Checked after close(), which flushes, so write errors such as a full disk show.
  file.close();
  if (!file.good()) {
    std::cerr << "[ERROR] Error writing disassembly to: " << path << std::endl;
    return false;
  }

  return true;
}

// --capture-assembly: writes an .asm file for every kernel in the .kprops files of all
// devices and processes. Call after the traced processes are done writing.
inline void DumpKernelAssembly(const LoggerFactory* logger_factory,
                                       const std::string& data_dir) {
  // Fetched on the first .asm file, since fetching it creates the directory.
  std::string disasm_dir;
  size_t num_files = 0;

  // Device id -> its modules, keyed by kernel command id.
  std::map<int32_t, DeviceModuleProps> devices;
  // Kernels recorded with module id 0 (module created before tracing started).
  size_t num_no_module = 0;
  // (device, module id, pid, mangled name) of every kernel kept, since each
  // zeKernelCreate of a kernel writes a record with a fresh kernel id.
  std::set<std::tuple<int32_t, uint32_t, uint32_t, std::string>> seen;
  for (const std::string& props_file :
       logger_factory->SearchFilesByType(LOGGER_TYPE_KPROPS, LoggerFactory::kAnyDevice)) {
    int32_t device_id = -1;
    if (!LoggerFactory::GetFileNameDeviceId(props_file, device_id)) {
      continue;
    }
    const uint32_t pid = LoggerFactory::GetFileNamePid(props_file);

    DeviceModuleProps& modules = devices[device_id];
    std::ifstream kpf(props_file);
    KernelPropsRecord record;
    while (ReadKernelPropsRecord(kpf, record)) {
      if (record.module_id_ == 0) {
        // Reported once below, not per kernel: the run itself is fine.
        ++num_no_module;
        continue;
      }
      // A kernel created repeatedly keeps its first record, and so its first kernel id:
      // one .asm file per kernel, not per creation.
      if (!seen.emplace(device_id, record.module_id_, pid, record.name_).second) {
        continue;
      }
      modules[{record.module_id_, pid}].kernels_.insert(
          {record.kernel_id_, MakeKernelProps(std::move(record.name_), record.kernel_id_)});
    }
  }

  if (num_no_module > 0) {
    std::cerr << "[WARNING] No module binary for " << num_no_module
              << " kernel(s), e.g. of modules created before tracing started: their assembly "
                 "cannot be captured"
              << std::endl;
  }

  for (auto& [device_id, modules] : devices) {
    for (auto& entry : modules) {
      const uint32_t pid = entry.first.second;
      for (auto& [kernel_id, props] : entry.second.kernels_) {
        const std::vector<uint8_t>& binary = GetModuleBinary(logger_factory, data_dir, entry);
        if (!FindKernelBinary(binary, props)) {
          std::cerr << "[ERROR] No code found for kernel "
                    << utils::Demangle(std::get<0>(props).c_str()) << " of process " << pid
                    << ": its assembly cannot be captured" << std::endl;
          continue;
        }

        DisassembleKernel(binary, pid, props, &entry.second.compilation_directories_);

        if (disasm_dir.empty()) {
          disasm_dir = logger_factory->GetDisasmDirPath();
        }
        if (WriteOutKernelAssembly(logger_factory, disasm_dir, device_id, pid, props)) {
          ++num_files;
        }

        // Done with the kernel: drop its listing rather than hold every kernel's at once.
        props = MakeKernelProps(std::string(), kernel_id);
      }

      // And with the module.
      entry.second.native_binary_.clear();
      entry.second.native_binary_.shrink_to_fit();
    }
  }

  if (num_files > 0) {
    std::cerr << "[INFO] Kernel assembly is stored in " << disasm_dir << std::endl;
  }
}

#endif  // VTUNE_LITE_UTILS_KERNEL_ASM_WRITER_H_
