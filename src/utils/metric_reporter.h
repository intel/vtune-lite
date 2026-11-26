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

#define KERNEL_INFO_ID_NO_KERNEL       0   // the KernelInfoId of idle samples ("NoKernel")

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
// one with data is named.
inline void PrintReportFiles(const char* what, const std::shared_ptr<UniLogger>& metrics,
                             const std::shared_ptr<UniLogger>& kernel_info) {
  if (metrics != nullptr && !metrics->IsEmpty()) {
    std::cerr << "[INFO] " << what << " metrics are stored in " << metrics->GetLogFileName() << std::endl;
  }
  if (kernel_info != nullptr && !kernel_info->IsEmpty()) {
    std::cerr << "[INFO] Kernel info is stored in " << kernel_info->GetLogFileName() << std::endl;
  }
}

// Writes a metric report, one kernel (or kernel instance) at a time, split in two files
// joined by the kernel info key:
//   kernel info:  <info header>                metrics:  <key header><sep><columns>
//                 <info row>, once per key               <key><sep><row>
// The metrics always go to files (without -o, to default names; see
// LegacyLoggerFactory), never to the console.
//
// The two layouts vtune-lite writes:
//   kInstances  query and time-based sampling, rows per kernel instance
//               kernel info: KernelInfoId, Kernel
//               metrics:     GlobalInstanceId, KernelInfoId, <columns>
//               The KernelInfoId comes with the kernel: the collector gets it for the
//               full kernel name (UniKernelInfoId, unikernel.h), so a kernel launched
//               with another group count, or a memory command of another size, has
//               another one, and so does one launched through the other runtime
//               (Level Zero or OpenCL). The ids are unique in the file, so across
//               the devices of a legacy report too; the -k report, which merges the
//               kernels of all the application's processes, renumbers them to be.
//   kStalls     stall sampling, rows per kernel
//               kernel info: Pid, KernelId, Kernel
//               metrics:     Pid, KernelId, <columns>
// Both layouts separate fields with ", ", and lead each kernel info row with the key
// and end it with the kernel name.
class MetricReporter {
 public:
  enum class Layout { kInstances, kStalls };

  // kernel_info must not be null.
  MetricReporter(std::shared_ptr<UniLogger> metrics, std::shared_ptr<UniLogger> kernel_info,
                 Layout layout)
      : metrics_(std::move(metrics)), kernel_info_(std::move(kernel_info)),
        text_(layout == Layout::kInstances ? kInstancesText : kStallsText), sep_(text_.sep_) {}

  // Starts a device's part of a legacy report, where all devices share the files: the
  // "=== Device #N Metrics ===" banner in both, then the device's own headers and kernels.
  void BeginDevice(int32_t device_id) {
    const std::string banner = "\n=== Device #" + std::to_string(device_id) + " Metrics ===\n";
    metrics_->Log(banner);
    kernel_info_->Log(banner);
    info_keys_.clear();
    columns_.clear();
  }

  // Opens a kernel instance (kInstances): name is the full kernel name, quoted, and
  // kernel_info_id its KernelInfoId.
  void BeginInstance(const std::string& name, uint64_t kernel_info_id, uint64_t instance_id,
                     const std::string& columns) {
    const std::string id = std::to_string(kernel_info_id);
    BeginKernel(id, id + sep_ + name, std::to_string(instance_id) + sep_ + id, columns);
  }

  // Opens a kernel (kStalls): name is quoted, key its "pid, kernel id".
  void BeginStallKernel(const std::string& name, const std::string& key,
                        const std::string& columns) {
    BeginKernel(key, key + sep_ + name, key, columns);
  }

  // A row of the current kernel, without its key.
  void Row(const std::string& row) {
    metrics_->Log(key_ + sep_ + row + "\n");
  }

  void Flush() {
    metrics_->Flush();
    kernel_info_->Flush();
  }

 private:
  //   info_key  identifies the kernel info row, written once per device
  //   info_row  the kernel info row
  //   key       the key columns' values, leading each of the kernel's metrics rows
  //   columns   the header of the kernel's rows
  void BeginKernel(const std::string& info_key, const std::string& info_row,
                   const std::string& key, const std::string& columns) {
    key_ = key;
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
  };
  static constexpr LayoutText kInstancesText{", ", "KernelInfoId, Kernel",
                                             "GlobalInstanceId, KernelInfoId"};
  static constexpr LayoutText kStallsText{", ", "Pid, KernelId, Kernel", "Pid, KernelId"};

  const LayoutText& text_;
  const std::string sep_;  // text_.sep_, as a string to concatenate with
  std::unordered_set<std::string> info_keys_;
  std::string columns_;
  std::string key_;
};
