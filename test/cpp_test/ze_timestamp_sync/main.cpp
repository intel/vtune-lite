//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

// Host <-> device timestamp synchronization test.
//
// All Level Zero GPU devices of one driver share a single context. Each device
// gets one command queue and one closed command list that
//   1. signals the per-device "started" event, so the host can tell that the
//      device has really begun to execute the list, and then
//   2. launches TimestampSyncKernel, which waits on a common, host-signaled
//      event and signals the per-device "kernel done" event.
//
// Every iteration:
//   1. all events are reset and the command list of every device is submitted
//      with zeCommandQueueExecuteCommandLists,
//   2. the host sleeps for a while (so every device is parked on the wait),
//   3. the host checks that the "started" event is signaled on all devices and
//      that no kernel has completed yet,
//   4. the host signals the common event with zeEventHostSignal, which releases
//      all devices at (nearly) the same moment,
//   5. the host waits for all queues and sleeps for the inter-iteration delay.
//
// The kernel increments a counter, so after iteration N the counter of every
// device must be N + 1.
//
// When traced with vtune-lite (e.g. --chrome-call-logging --chrome-kernel-logging --output-format json)
// the kernel start timestamps on every device must be shortly after the host
// zeEventHostSignal call of the same iteration. check_timestamps.py validates it.

#include <chrono>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <thread>
#include <vector>
#include <ittnotify.h>

#include "utils/ze_utils.h"

#define ZE_CHECK(call)                                                        \
  do {                                                                        \
    ze_result_t status_ = (call);                                             \
    if (status_ != ZE_RESULT_SUCCESS) {                                       \
      std::cerr << "[ERROR] " << #call << " failed with 0x" << std::hex       \
                << status_ << std::dec << std::endl;                          \
      std::exit(EXIT_FAILURE);                                                \
    }                                                                         \
  } while (0)

#define KERNEL_NAME "TimestampSyncKernel"
#define MODULE_NAME "timestamp_sync.spv"

static void Usage(const char *name) {
  std::cout << "Usage: " << name << " [options]" << std::endl
            << "  -i, --iterations <n>        number of iterations (default 10)" << std::endl
            << "  -d, --delay <ms>            delay between iterations in ms (default 100)" << std::endl
            << "  -s, --signal-delay <ms>     delay between submission and host signal in ms (default 20)" << std::endl
            << "  -h, --help                  print this help" << std::endl;
}

static bool ParseUint(const char *str, uint32_t &value) {
  char *end = nullptr;
  unsigned long v = std::strtoul(str, &end, 10);
  if (end == str || *end != '\0') {
    return false;
  }
  value = static_cast<uint32_t>(v);
  return true;
}

// All GPU devices of the first Level Zero driver that has any. A context cannot
// span drivers, and the common event must be shared by all devices.
static std::vector<ze_device_handle_t> GetGpuDevices(ze_driver_handle_t &driver) {
  for (auto candidate : utils::ze::GetDriverList()) {
    std::vector<ze_device_handle_t> devices;
    for (auto device : utils::ze::GetDeviceList(candidate)) {
      ze_device_properties_t props{ZE_STRUCTURE_TYPE_DEVICE_PROPERTIES, };
      ZE_CHECK(zeDeviceGetProperties(device, &props));
      if (props.type == ZE_DEVICE_TYPE_GPU) {
        devices.push_back(device);
      }
    }
    if (!devices.empty()) {
      driver = candidate;
      return devices;
    }
  }
  driver = nullptr;
  return std::vector<ze_device_handle_t>();
}

int main(int argc, char *argv[]) {
  uint32_t iterations = 10;
  uint32_t delay_ms = 100;
  uint32_t signal_delay_ms = 20;

  for (int i = 1; i < argc; ++i) {
    std::string arg = argv[i];
    uint32_t *target = nullptr;
    if (arg == "-i" || arg == "--iterations") {
      target = &iterations;
    } else if (arg == "-d" || arg == "--delay") {
      target = &delay_ms;
    } else if (arg == "-s" || arg == "--signal-delay") {
      target = &signal_delay_ms;
    } else if (arg == "-h" || arg == "--help") {
      Usage(argv[0]);
      return EXIT_SUCCESS;
    } else {
      std::cerr << "[ERROR] Unknown option " << arg << std::endl;
      Usage(argv[0]);
      return EXIT_FAILURE;
    }
    if (i + 1 >= argc || !ParseUint(argv[i + 1], *target)) {
      std::cerr << "[ERROR] Invalid or missing value for " << arg << std::endl;
      return EXIT_FAILURE;
    }
    ++i;
  }

  if (iterations == 0) {
    std::cerr << "[ERROR] Number of iterations must be positive" << std::endl;
    return EXIT_FAILURE;
  }

  std::vector<uint8_t> binary = utils::LoadBinaryFile(
      utils::GetExecutablePath() + MODULE_NAME);
  if (binary.empty()) {
    std::cerr << "[ERROR] Unable to find module " << MODULE_NAME << std::endl;
    return EXIT_FAILURE;
  }

  __itt_domain *itt_domain = __itt_domain_create("TimestampSync");
  __itt_string_handle *itt_iter_name = __itt_string_handle_create("Iteration");
  __itt_string_handle *itt_epoch_signal = __itt_string_handle_create("epoch_signal");

  ZE_CHECK(zeInit(ZE_INIT_FLAG_GPU_ONLY));

  ze_driver_handle_t driver = nullptr;
  std::vector<ze_device_handle_t> devices = GetGpuDevices(driver);
  if (devices.empty()) {
    std::cerr << "[ERROR] No Level Zero GPU devices found" << std::endl;
    return EXIT_FAILURE;
  }

  ze_context_handle_t context = nullptr;
  ze_context_desc_t context_desc = {ZE_STRUCTURE_TYPE_CONTEXT_DESC, nullptr, 0};
  ZE_CHECK(zeContextCreate(driver, &context_desc, &context));

  // Event 0 is the common event the host signals, events 1 + 2 * i and
  // 2 + 2 * i belong to device i.
  uint32_t event_count = 1 + 2 * static_cast<uint32_t>(devices.size());
  ze_event_pool_desc_t pool_desc = {ZE_STRUCTURE_TYPE_EVENT_POOL_DESC, nullptr,
                                    ZE_EVENT_POOL_FLAG_HOST_VISIBLE, event_count};
  ze_event_pool_handle_t pool = nullptr;
  ZE_CHECK(zeEventPoolCreate(context, &pool_desc,
                             static_cast<uint32_t>(devices.size()), devices.data(), &pool));

  auto create_event = [&](uint32_t index) {
    ze_event_desc_t desc = {ZE_STRUCTURE_TYPE_EVENT_DESC, nullptr, index,
                            ZE_EVENT_SCOPE_FLAG_HOST, ZE_EVENT_SCOPE_FLAG_HOST};
    ze_event_handle_t event = nullptr;
    ZE_CHECK(zeEventCreate(pool, &desc, &event));
    return event;
  };

  // Common event, waited on by the kernel of every device and signaled by the host.
  ze_event_handle_t common_event = create_event(0);

  std::vector<ze_module_handle_t> modules;
  std::vector<ze_kernel_handle_t> kernels;
  std::vector<ze_command_queue_handle_t> queues;
  std::vector<ze_command_list_handle_t> cmd_lists;
  std::vector<ze_event_handle_t> started_events;  // signaled by the device before the kernel
  std::vector<ze_event_handle_t> done_events;     // signaled by the device when the kernel is done
  std::vector<uint32_t *> counters;

  for (size_t i = 0; i < devices.size(); ++i) {
    ze_device_handle_t device = devices[i];
    std::cout << "Device #" << i << ": " << utils::ze::GetDeviceName(device) << std::endl;

    ze_module_desc_t module_desc = {ZE_STRUCTURE_TYPE_MODULE_DESC, nullptr,
                                    ZE_MODULE_FORMAT_IL_SPIRV,
                                    static_cast<uint32_t>(binary.size()), binary.data(),
                                    nullptr, nullptr};
    ze_module_handle_t module = nullptr;
    ZE_CHECK(zeModuleCreate(context, device, &module_desc, &module, nullptr));
    modules.push_back(module);

    ze_kernel_desc_t kernel_desc = {ZE_STRUCTURE_TYPE_KERNEL_DESC, nullptr, 0, KERNEL_NAME};
    ze_kernel_handle_t kernel = nullptr;
    ZE_CHECK(zeKernelCreate(module, &kernel_desc, &kernel));
    ZE_CHECK(zeKernelSetGroupSize(kernel, 1, 1, 1));
    kernels.push_back(kernel);

    // Shared allocation so the host can read the counter without an extra copy.
    ze_device_mem_alloc_desc_t device_alloc_desc = {
        ZE_STRUCTURE_TYPE_DEVICE_MEM_ALLOC_DESC, nullptr, 0, 0};
    ze_host_mem_alloc_desc_t host_alloc_desc = {
        ZE_STRUCTURE_TYPE_HOST_MEM_ALLOC_DESC, nullptr, 0};
    void *counter = nullptr;
    ZE_CHECK(zeMemAllocShared(context, &device_alloc_desc, &host_alloc_desc,
                              sizeof(uint32_t), sizeof(uint32_t), device, &counter));
    *static_cast<uint32_t *>(counter) = 0;
    ZE_CHECK(zeKernelSetArgumentValue(kernel, 0, sizeof(counter), &counter));
    counters.push_back(static_cast<uint32_t *>(counter));

    started_events.push_back(create_event(1 + 2 * static_cast<uint32_t>(i)));
    done_events.push_back(create_event(2 + 2 * static_cast<uint32_t>(i)));

    ze_command_queue_desc_t queue_desc = {
        ZE_STRUCTURE_TYPE_COMMAND_QUEUE_DESC, nullptr, 0, 0, 0,
        ZE_COMMAND_QUEUE_MODE_ASYNCHRONOUS, ZE_COMMAND_QUEUE_PRIORITY_NORMAL};
    ze_command_queue_handle_t queue = nullptr;
    ZE_CHECK(zeCommandQueueCreate(context, device, &queue_desc, &queue));
    queues.push_back(queue);

    ze_command_list_desc_t list_desc = {ZE_STRUCTURE_TYPE_COMMAND_LIST_DESC, nullptr, 0, 0};
    ze_command_list_handle_t cmd_list = nullptr;
    ZE_CHECK(zeCommandListCreate(context, device, &list_desc, &cmd_list));

    // First signal that the device started to execute the list, then launch the
    // kernel which waits for the common event.
    ZE_CHECK(zeCommandListAppendSignalEvent(cmd_list, started_events[i]));
    ze_group_count_t group_count = {1, 1, 1};
    ZE_CHECK(zeCommandListAppendLaunchKernel(cmd_list, kernel, &group_count,
                                             done_events[i], 1, &common_event));
    ZE_CHECK(zeCommandListClose(cmd_list));
    cmd_lists.push_back(cmd_list);
  }

  int status = EXIT_SUCCESS;
  for (uint32_t iter = 0; iter < iterations; ++iter) {
    __itt_task_begin(itt_domain, __itt_null, __itt_null, itt_iter_name);

    ZE_CHECK(zeEventHostReset(common_event));
    for (size_t i = 0; i < devices.size(); ++i) {
      ZE_CHECK(zeEventHostReset(started_events[i]));
      ZE_CHECK(zeEventHostReset(done_events[i]));
    }

    for (size_t i = 0; i < devices.size(); ++i) {
      ZE_CHECK(zeCommandQueueExecuteCommandLists(queues[i], 1, &cmd_lists[i], nullptr));
    }

    // Give every device time to start the list and reach the wait on the common event.
    std::this_thread::sleep_for(std::chrono::milliseconds(signal_delay_ms));

    for (size_t i = 0; i < devices.size(); ++i) {
      if (zeEventQueryStatus(started_events[i]) != ZE_RESULT_SUCCESS) {
        std::cerr << "[ERROR] Iteration " << iter << ": device #" << i
                  << " did not signal the start event" << std::endl;
        status = EXIT_FAILURE;
      }
      if (zeEventQueryStatus(done_events[i]) == ZE_RESULT_SUCCESS) {
        std::cerr << "[ERROR] Iteration " << iter << ": device #" << i
                  << " completed the kernel before the common event was signaled" << std::endl;
        status = EXIT_FAILURE;
      }
    }

    auto signal_time = std::chrono::system_clock::now();
    ZE_CHECK(zeEventHostSignal(common_event));

    for (size_t i = 0; i < devices.size(); ++i) {
      ZE_CHECK(zeCommandQueueSynchronize(queues[i], UINT64_MAX));
    }
    auto done_time = std::chrono::system_clock::now();

    for (size_t i = 0; i < devices.size(); ++i) {
      if (*counters[i] != iter + 1) {
        std::cerr << "[ERROR] Iteration " << iter << ": device #" << i << " counter "
                  << *counters[i] << " does not match expected " << iter + 1 << std::endl;
        status = EXIT_FAILURE;
      }
    }

    uint64_t epoch_signal_time_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(signal_time.time_since_epoch()).count();

    __itt_metadata_add(itt_domain, __itt_null, itt_epoch_signal, __itt_metadata_u64, 1, &epoch_signal_time_ns);
    __itt_task_end(itt_domain);

    std::cout << "Iteration " << iter << " [" << epoch_signal_time_ns << "]: all "
              << devices.size() << " device(s) done "
              << std::chrono::duration_cast<std::chrono::microseconds>(done_time - signal_time).count()
              << " us after host signal" << std::endl;

    if (iter + 1 < iterations) {
      std::this_thread::sleep_for(std::chrono::milliseconds(delay_ms));
    }
  }

  for (size_t i = 0; i < devices.size(); ++i) {
    ZE_CHECK(zeCommandListDestroy(cmd_lists[i]));
    ZE_CHECK(zeCommandQueueDestroy(queues[i]));
    ZE_CHECK(zeEventDestroy(done_events[i]));
    ZE_CHECK(zeEventDestroy(started_events[i]));
    ZE_CHECK(zeMemFree(context, counters[i]));
    ZE_CHECK(zeKernelDestroy(kernels[i]));
    ZE_CHECK(zeModuleDestroy(modules[i]));
  }
  ZE_CHECK(zeEventDestroy(common_event));
  ZE_CHECK(zeEventPoolDestroy(pool));
  ZE_CHECK(zeContextDestroy(context));

  std::cout << (status == EXIT_SUCCESS ? "PASSED" : "FAILED") << std::endl;
  return status;
}
