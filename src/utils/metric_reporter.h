//==============================================================
// Copyright (C) Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

#pragma once

#include <atomic>
#include <cstdint>
#include <iostream>
#include <map>
#include <memory>
#include <string>
#include <unordered_set>
#include <utility>

#include "utils/unilogger.h"

// A kernel's name in parts. The kernel and its shape are fixed for a kernel id; the
// launch shape can change from one launch (kernel instance) to the next:
//   compute  shape_ "SIMD16 {64; 8; 1}": SIMD width and group size, only the group size
//            if the SIMD width is unknown; launch_shape_ "{56; 1; 1}": group count
//   memory   shape_ ""; launch_shape_ "128000000": bytes, "" if there are none
//   other    shape_ ""; launch_shape_ ""
// None of them is quoted.
struct KernelNameParts {
  std::string kernel_;
  std::string shape_;
  std::string launch_shape_;
};

// The shape fields of KernelNameParts: dims is "{x; y; z}", simd_prefix "SIMD16 ",
// "SIMD_ANY " (width 1) or "" (width unknown).
inline std::string DimsField(uint64_t x, uint64_t y, uint64_t z) {
  return "{" + std::to_string(x) + "; " + std::to_string(y) + "; " + std::to_string(z) + "}";
}

inline std::string SimdPrefix(uint64_t simd_width) {
  if (simd_width == 0) {
    return "";
  }
  return "SIMD" + (simd_width == 1 ? std::string("_ANY") : std::to_string(simd_width)) + " ";
}

// A .ktime record (see ReadKernelTimeRecord()), a field per line.
inline std::string KernelTimeRecordText(int32_t subdevice_id, uint64_t instance_id,
                                        uint64_t kernel_id, uint64_t start, uint64_t end,
                                        const KernelNameParts& name) {
  return std::to_string(subdevice_id) + "\n" + std::to_string(instance_id) + "\n" +
         std::to_string(kernel_id) + "\n" + std::to_string(start) + "\n" +
         std::to_string(end) + "\n" + name.kernel_ + "\n" + name.shape_ + "\n" +
         name.launch_shape_ + "\n";
}

// A CSV string cell (RFC 4180): quoted, with embedded quotes doubled. Every string cell
// needs it, since instruction text and demangled names contain commas.
inline std::string QuoteField(const std::string& value) {
  std::string cell("\"");
  for (const char c : value) {
    if (c == '"') {
      cell += '"';
    }
    cell += c;
  }
  cell += '"';
  return cell;
}

// The full kernel name rebuilt from its parts, unquoted, as GetZeKernelCommandName() makes
// it: "name[SIMD16 {56; 1; 1} {64; 8; 1}]", "name[128000000]" or "name". A compute kernel's
// shape is "[SIMD<n> ]{group size}", and its group count goes before the group size.
inline std::string FullKernelName(const KernelNameParts& parts) {
  const std::string& shape = parts.shape_;
  const std::string& launch = parts.launch_shape_;
  if (launch.empty()) {
    return parts.kernel_;
  }
  if (launch[0] != '{') {  // memory: the size
    return parts.kernel_ + "[" + launch + "]";
  }
  const size_t group_size = shape.find('{');
  if (group_size == 0 || group_size == std::string::npos) {
    // No SIMD width: no "[" either, as the collector has always written it
    return parts.kernel_ + " " + launch + " " + shape + "]";
  }
  return parts.kernel_ + "[" + shape.substr(0, group_size) + launch + " " +
         shape.substr(group_size) + "]";
}

// Names the files of a legacy report on stderr; what is "Kernel" or "Device". A file
// nothing was written to is removed when its logger closes (UniLogger::Close()), so only
// one with data is named. Neither is named when the metrics went to the console (stderr).
inline void PrintReportFiles(const char* what, const std::shared_ptr<UniLogger>& metrics,
                             const std::shared_ptr<UniLogger>& kernel_info) {
  if (metrics != nullptr && !metrics->IsEmpty()) {
    std::cerr << "[INFO] " << what << " metrics are stored in " << metrics->GetLogFileName() << std::endl;
  }
  if (kernel_info != nullptr && !kernel_info->IsEmpty()) {
    std::cerr << "[INFO] Kernel info is stored in " << kernel_info->GetLogFileName() << std::endl;
  }
}

// Writes a metric report, one kernel (or kernel instance) at a time. To a metrics file,
// it is split in two tables, joined by the kernel info key:
//   kernel info:  <info header>                metrics:  <key header><sep><columns>
//                 <info row>, once per key               <key><sep><row>
// Otherwise (metrics on the console, stderr) each kernel is a section of the one stream:
//   \n<label> / <identity> / <columns> / <rows>
//
// The two layouts vtune-lite writes:
//   kInstances  query and time-based sampling, a section per kernel instance
//               kernel info: KernelInfoId, Kernel
//               metrics:     GlobalInstanceId, KernelInfoId, <columns>
//               console:     Kernel, GlobalInstanceId
//               A kernel launched with another launch shape (group count, or size of a
//               memory command) is another kernel here: each kernel id and launch shape
//               gets its own KernelInfoId, with the full name (FullKernelName()).
//               KernelInfoIds are unique in the process, so across the devices of a
//               legacy report too.
//   kStalls     stall sampling, a section per kernel
//               kernel info: Kernel,Pid,KernelId
//               metrics:     Pid,KernelId,<columns>
//               console:     Kernel,Pid,KernelId
class MetricReporter {
 public:
  enum class Layout { kInstances, kStalls };

  // kernel_info must not be null.
  MetricReporter(std::shared_ptr<UniLogger> metrics, std::shared_ptr<UniLogger> kernel_info,
                 Layout layout)
      : metrics_(std::move(metrics)), kernel_info_(std::move(kernel_info)),
        text_(layout == Layout::kInstances ? kInstancesText : kStallsText), sep_(text_.sep_),
        split_(metrics_->IsLogToFile()) {}

  // Starts a device's part of a legacy report, where all devices share the files: the
  // "=== Device #N Metrics ===" banner in both, then the device's own headers and kernels.
  void BeginDevice(int32_t device_id) {
    const std::string banner = "\n=== Device #" + std::to_string(device_id) + " Metrics ===\n";
    metrics_->Log(banner);
    if (split_) {
      kernel_info_->Log(banner);
    }
    info_keys_.clear();
    kernel_info_ids_.clear();
    columns_.clear();
  }

  // Opens a kernel instance (kInstances). console_name (unquoted), if given, replaces the
  // full kernel name on the console.
  void BeginInstance(const KernelNameParts& parts, uint64_t kernel_id, uint64_t instance_id,
                     const std::string& columns, const std::string& console_name = "") {
    const std::string gid = std::to_string(instance_id);
    const std::string identity =
        QuoteField(console_name.empty() ? FullKernelName(parts) : console_name) + sep_ + gid;
    if (!split_) {  // the console has no kernel info table, so no KernelInfoId
      BeginKernel("", "", "", identity, columns);
      return;
    }
    const std::string id = std::to_string(KernelInfoId(kernel_id, parts.launch_shape_));
    BeginKernel(id, id + sep_ + QuoteField(FullKernelName(parts)), gid + sep_ + id, identity,
                columns);
  }

  // Opens a kernel (kStalls): name is quoted, key its "pid,kernel id".
  void BeginStallKernel(const std::string& name, const std::string& key,
                        const std::string& columns) {
    BeginKernel(key, name + sep_ + key, key, name + sep_ + key, columns);
  }

  // A row of the current kernel, without its key.
  void Row(const std::string& row) {
    if (split_) {
      metrics_->Log(key_ + sep_ + row + "\n");
    } else {
      metrics_->Log(row + "\n");
    }
  }

  void Flush() {
    metrics_->Flush();
    kernel_info_->Flush();  // nothing buffered when not split
  }

 private:
  //   info_key  identifies the kernel info row, written once per device
  //   info_row  the kernel info row
  //   key       the key columns' values, leading each of the kernel's metrics rows
  //   identity  the console section's row under the label
  //   columns   the header of the kernel's rows
  void BeginKernel(const std::string& info_key, const std::string& info_row,
                   const std::string& key, const std::string& identity,
                   const std::string& columns) {
    key_ = key;
    if (!split_) {
      // The leading newline puts a blank line before every section.
      metrics_->Log("\n" + std::string(text_.label_) + "\n" + identity + "\n" + columns + "\n");
      return;
    }

    if (info_keys_.empty()) {  // the device's first kernel
      kernel_info_->Log(std::string(text_.info_header_) + "\n");
    }
    if (info_keys_.insert(info_key).second) {
      kernel_info_->Log(info_row + "\n");
    }

    // Rewritten only if a kernel's columns differ, e.g. query's optional SubDeviceId.
    if (columns != columns_) {
      metrics_->Log(text_.key_header_ + sep_ + columns + "\n");
      columns_ = columns;
    }
  }

  // The KernelInfoId of a kernel launched with launch_shape: the one it got earlier on
  // this device, or the next unused one.
  uint64_t KernelInfoId(uint64_t kernel_id, const std::string& launch_shape) {
    const auto [it, inserted] =
        kernel_info_ids_.try_emplace(std::make_pair(kernel_id, launch_shape), 0);
    if (inserted) {
      it->second = next_kernel_info_id_++;
    }
    return it->second;
  }

  std::shared_ptr<UniLogger> metrics_;
  std::shared_ptr<UniLogger> kernel_info_;
  // A layout's fixed text (see the class comment).
  struct LayoutText {
    const char* sep_;
    const char* info_header_;
    const char* key_header_;
    const char* label_;
  };
  static constexpr LayoutText kInstancesText{", ", "KernelInfoId, Kernel",
                                             "GlobalInstanceId, KernelInfoId",
                                             "Kernel, GlobalInstanceId"};
  static constexpr LayoutText kStallsText{",", "Kernel,Pid,KernelId", "Pid,KernelId",
                                          "Kernel,Pid,KernelId"};

  const LayoutText& text_;
  const std::string sep_;  // text_.sep_, as a string to concatenate with
  // False only when the metrics go to the console (legacy mode without an output file;
  // UniLogger writes to stderr). Both loggers then share it, where two interleaved
  // tables could not be joined, so each kernel is a section of the one stream instead.
  const bool split_;
  std::unordered_set<std::string> info_keys_;
  // kInstances: (kernel id, launch shape) to its KernelInfoId, for the current device.
  std::map<std::pair<uint64_t, std::string>, uint64_t> kernel_info_ids_;
  // Shared by every reporter of the process: in legacy mode each device has its own
  // reporter, all writing to the one kernel info file, so the ids must not restart.
  static inline std::atomic<uint64_t> next_kernel_info_id_{0};
  std::string columns_;
  std::string key_;
};
