//==============================================================
// Copyright (C) Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <unordered_set>

#include "utils/unilogger.h"

// A kernel's name in parts. The kernel and its shape are fixed for a kernel id; the
// launch shape can change from one launch (kernel instance) to the next:
//   compute  shape "SIMD16 {64; 8; 1}": SIMD width and group size, only the group size
//            if the SIMD width is unknown; launch_shape "{56; 1; 1}": group count
//   memory   shape ""; launch_shape "128000000": bytes, "" if there are none
//   other    shape ""; launch_shape ""
// None of them is quoted.
struct KernelNameParts {
  std::string kernel;
  std::string shape;
  std::string launch_shape;
};

inline std::string QuoteField(const std::string& str) {
  return "\"" + str + "\"";
}

// The full, quoted kernel name rebuilt from its parts, as GetZeKernelCommandName() makes
// it: "name[SIMD16 {56; 1; 1} {64; 8; 1}]", "name[128000000]" or "name".
inline std::string FullKernelName(const KernelNameParts& parts) {
  std::string name = parts.kernel;
  const std::string& shape = parts.shape;
  const std::string& launch = parts.launch_shape;
  if (!launch.empty() && launch[0] == '{') {  // compute: the group count goes before the group size
    const size_t space = shape.find(' ');
    if (!shape.empty() && shape[0] != '{' && space != std::string::npos) {
      name += "[" + shape.substr(0, space) + " " + launch + shape.substr(space) + "]";
    } else {
      name += " " + launch + " " + shape + "]";  // no SIMD width
    }
  } else if (!launch.empty()) {
    name += "[" + launch + "]";
  }
  return QuoteField(name);
}

// Writes a metric report, one kernel (or kernel instance) at a time. With a kernel info
// logger and a metrics file, it is split in two tables joined by the kernel info key:
//   kernel info:  <info header>                metrics:  <key header><sep><columns>
//                 <info row>, once per key               <key><sep><row>
// Otherwise (metrics on stdout) each kernel is a section of the one stream:
//   \n<label> / <identity> / <columns> / <rows>
//
// The two layouts vtune-lite writes:
//   kInstances  query and time-based sampling, a section per kernel instance
//               kernel info: KernelId, Kernel, Shape
//               metrics:     GlobalInstanceId, KernelId, LaunchShape, <columns>
//               stdout:      Kernel, GlobalInstanceId
//   kStalls     stall sampling, a section per kernel
//               kernel info: Kernel,Pid,KernelId
//               metrics:     Pid,KernelId,<columns>
//               stdout:      Kernel,Pid,KernelId
class MetricReporter {
 public:
  enum class Layout { kInstances, kStalls };

  MetricReporter(std::shared_ptr<UniLogger> metrics, std::shared_ptr<UniLogger> kernel_info,
                 Layout layout)
      : metrics_(std::move(metrics)), kernel_info_(std::move(kernel_info)),
        sep_(layout == Layout::kInstances ? ", " : ","),
        info_header_(layout == Layout::kInstances ? "KernelId, Kernel, Shape" : "Kernel,Pid,KernelId"),
        key_header_(layout == Layout::kInstances ? "GlobalInstanceId, KernelId, LaunchShape" : "Pid,KernelId"),
        label_(layout == Layout::kInstances ? "Kernel, GlobalInstanceId" : "Kernel,Pid,KernelId"),
        split_(kernel_info_ != nullptr && metrics_->IsLogToFile()) {}

  // The legacy "=== Device #N Metrics ===" banner, into both files; each device's
  // tables then start with their own headers and list their own kernels.
  void Banner(const std::string& banner) {
    metrics_->Log(banner);
    if (split_) {
      kernel_info_->Log(banner);
    }
    kernel_info_header_written_ = false;
    info_keys_.clear();
    columns_.clear();
  }

  // Opens a kernel instance (kInstances). console_name, if given, replaces the full
  // kernel name on stdout.
  void BeginInstance(const KernelNameParts& parts, uint64_t kernel_id, uint64_t instance_id,
                     const std::string& columns, const std::string& console_name = "") {
    const std::string id = std::to_string(kernel_id);
    const std::string gid = std::to_string(instance_id);
    BeginKernel(id, id + sep_ + QuoteField(parts.kernel) + sep_ + QuoteField(parts.shape),
                gid + sep_ + id + sep_ + QuoteField(parts.launch_shape),
                (console_name.empty() ? FullKernelName(parts) : console_name) + sep_ + gid,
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
    if (split_) {
      kernel_info_->Flush();
    }
  }

  // Whether anything was written to the metrics / kernel info file. A file nothing was
  // written to is removed when its logger closes (UniLogger::Close()), so only a file
  // these return true for should be reported to the user.
  bool WroteMetrics() { return !metrics_->IsEmpty(); }  // false on stdout
  bool WroteKernelInfo() { return split_ && !kernel_info_->IsEmpty(); }

 private:
  //   info_key  identifies the kernel info row, written once per device
  //   info_row  the kernel info row
  //   key       the key columns' values, leading each of the kernel's metrics rows
  //   identity  the stdout section's row under the label
  //   columns   the header of the kernel's rows
  void BeginKernel(const std::string& info_key, const std::string& info_row,
                   const std::string& key, const std::string& identity,
                   const std::string& columns) {
    key_ = key;
    if (!split_) {
      // The leading newline puts a blank line before every section.
      metrics_->Log("\n" + label_ + "\n" + identity + "\n" + columns + "\n");
      return;
    }

    if (!kernel_info_header_written_) {
      kernel_info_->Log(info_header_ + "\n");
      kernel_info_header_written_ = true;
    }
    if (info_keys_.insert(info_key).second) {
      kernel_info_->Log(info_row + "\n");
    }

    // Rewritten only if a kernel's columns differ, e.g. query's optional SubDeviceId.
    if (columns != columns_) {
      metrics_->Log(key_header_ + sep_ + columns + "\n");
      columns_ = columns;
    }
  }

  std::shared_ptr<UniLogger> metrics_;
  std::shared_ptr<UniLogger> kernel_info_;
  const std::string sep_;
  const std::string info_header_;
  const std::string key_header_;
  const std::string label_;
  const bool split_;
  bool kernel_info_header_written_ = false;
  std::unordered_set<std::string> info_keys_;
  std::string columns_;
  std::string key_;
};
