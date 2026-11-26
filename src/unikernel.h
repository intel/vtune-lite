//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

#ifndef VTUNE_LITE_UNIKERNEL_H
#define VTUNE_LITE_UNIKERNEL_H

#include <atomic>
#include <cstdint>
#include <iostream>
#include <mutex>
#include <shared_mutex>
#include <string>
#include <unordered_map>
#if BUILD_WITH_OPENCL
  #include <CL/cl.h>
  #include <CL/cl_ext_private.h>
#endif /* BUILD_WITH_OPENCL */
#include <level_zero/layers/zel_tracing_api.h>

#include "utils/metric_reporter.h"  // KERNEL_INFO_ID_NO_KERNEL

#define KERNEL_ID_INVALID              0
#define KERNEL_INSTANCE_ID_INVALID     0

class UniKernelId{
  public:
    static uint64_t GetKernelId(void) {
        return kernel_id_.fetch_add(1, std::memory_order::memory_order_relaxed);
    }

  private:
    inline static std::atomic<uint64_t> kernel_id_ = 1;  // start with 1
};

class UniKernelInstanceId{
  public:
    static uint64_t GetKernelInstanceId(void) {
        return kernel_instance_id_.fetch_add(1, std::memory_order::memory_order_relaxed);
    }

  private:
    inline static std::atomic<uint64_t> kernel_instance_id_ = 1;  // start with 1
};

// Ids of the kernel info file (KernelInfoId), one per full kernel name and runtime: the
// demangled name with its shapes, e.g. "name[SIMD16 {56; 1; 1} {64; 8; 1}]" or
// "name[128000000]", unquoted. A kernel launched with another group count, or a memory
// command of another size, is another name and so gets another id.
//
// Each runtime keeps its own UniKernelInfoIdMap (ze_kernel_info_ids_ in ze_collector.h,
// cl_kernel_info_ids_ in cl_collector.h), so a kernel launched through Level Zero and
// through OpenCL is two kernels, with two ids: the launch paths differ, and so may the
// launch parameters. The ids come from the one process-wide counter here, so they are
// still unique in the process, across runtimes and all devices of a legacy report.
class UniKernelInfoId{
  public:
    static uint64_t NewKernelInfoId(void) {
        return next_kernel_info_id_.fetch_add(1, std::memory_order::memory_order_relaxed);
    }

  private:
    inline static std::atomic<uint64_t> next_kernel_info_id_ = 1;  // 0 is KERNEL_INFO_ID_NO_KERNEL
};

// One runtime's full kernel name -> KernelInfoId map (see UniKernelInfoId). A name seen
// before is looked up under a shared lock; only a new name takes the lock exclusively.
class UniKernelInfoIdMap{
  public:
    uint64_t GetKernelInfoId(const std::string& full_name) {
        {
            std::shared_lock<std::shared_mutex> lock(mutex_);
            auto it = ids_.find(full_name);
            if (it != ids_.end()) {
                return it->second;
            }
        }
        std::unique_lock<std::shared_mutex> lock(mutex_);
        // Another thread may have added the name since the shared lock was released.
        auto [it, inserted] = ids_.try_emplace(full_name, 0);
        if (inserted) {
            it->second = UniKernelInfoId::NewKernelInfoId();
        }
        return it->second;
    }

  private:
    std::shared_mutex mutex_;
    std::unordered_map<std::string, uint64_t> ids_;
};

// Ids for the module binaries dumped for stall sampling. Process-wide rather than
// per collector: the id names a file in the shared data directory
// (LoggerFactory::GetModuleBinaryFileName) and is what a kernel record points at, so
// two collectors counting separately - Level Zero and OpenCL, or the OpenCL CPU and
// GPU collectors - would have one module's binary overwrite another's.
class UniModuleId{
  public:
    static uint32_t GetModuleId(void) {
        return module_id_.fetch_add(1, std::memory_order::memory_order_relaxed);
    }

  private:
    inline static std::atomic<uint32_t> module_id_ = 1;  // 0 means "no module binary"
};

enum FLOW_DIR {
  FLOW_NUL = 0,
  FLOW_D2H = 1,
  FLOW_H2D = 2,
};

struct ZeKernelCommandExecutionRecord {
  uint64_t kid_;
  uint64_t tid_;
  uint64_t kernel_command_id_;
  uint64_t start_time_;
  uint64_t end_time_;
  ze_device_handle_t device_;
  size_t mem_size_;
  int32_t tile_;
  uint32_t engine_ordinal_;
  uint32_t engine_index_;
  ze_group_count_t group_count_;
  bool implicit_scaling_;
};

struct ClKernelCommandExecutionRecord {
  uint64_t kid_;
  uint64_t tid_;
  int32_t  tile_;
  uint64_t kernel_command_id_;
  uint64_t start_time_;
  uint64_t end_time_;
#if BUILD_WITH_OPENCL
  cl_device_id device_;
  cl_device_pci_bus_info_khr pci_;
  cl_command_queue queue_;
#endif /* BUILD_WITH_OPENCL */
  // size_t mem_size_;
  // uint32_t engine_ordinal_;
  // uint32_t engine_index_;
  // ze_group_count_t group_count_;
  bool implicit_scaling_;
};
#endif // VTUNE_LITE_UNIKERNEL_H
