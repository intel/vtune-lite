//==============================================================
// Copyright (C) Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

#pragma once

#include <cstdint>
#include <iostream>
#include <memory>
#include <string>
#include <unordered_set>
#include <utility>

#include "utils/unilogger.h"

// A .ktime record (see ReadKernelTimeRecord()), a field per line. name is the full kernel
// name, quoted, as GetZeKernelCommandName() makes it.
inline std::string KernelTimeRecordText(int32_t subdevice_id, uint64_t instance_id,
                                        uint64_t kernel_info_id, uint64_t start, uint64_t end,
                                        const std::string& name) {
  return std::to_string(subdevice_id) + "\n" + std::to_string(instance_id) + "\n" +
         std::to_string(kernel_info_id) + "\n" + std::to_string(start) + "\n" +
         std::to_string(end) + "\n" + name + "\n";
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
//               The KernelInfoId comes with the kernel: the collector gets it for the
//               full kernel name (UniKernelInfoId, unikernel.h), so a kernel launched
//               with another group count, or a memory command of another size, has
//               another one. The ids are unique in the process, so across the devices
//               of a legacy report too.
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
    columns_.clear();
  }

  // Opens a kernel instance (kInstances): name is the full kernel name, quoted, and
  // kernel_info_id its KernelInfoId. console_name (quoted), if given, replaces name on
  // the console.
  void BeginInstance(const std::string& name, uint64_t kernel_info_id, uint64_t instance_id,
                     const std::string& columns, const std::string& console_name = "") {
    const std::string gid = std::to_string(instance_id);
    const std::string identity = (console_name.empty() ? name : console_name) + sep_ + gid;
    if (!split_) {  // the console has no kernel info table, so no KernelInfoId
      BeginKernel("", "", "", identity, columns);
      return;
    }
    const std::string id = std::to_string(kernel_info_id);
    BeginKernel(id, id + sep_ + name, gid + sep_ + id, identity, columns);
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
  std::string columns_;
  std::string key_;
};
