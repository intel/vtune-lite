//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

// Mutable command list: the tool keeps a shadow of every non-immediate command list, and
// every mutation must reach it. One kernel is appended with a command id and executed
// four times:
//   1. add_one,      DATA_SIZE / 2 groups of 1
//   2. add_one,      DATA_SIZE groups of 1      (group count updated)
//   3. multiply_two, DATA_SIZE groups of 1      (kernel switched)
//   4. multiply_two, DATA_SIZE / 2 groups of 2  (group count and group size updated)
// A second list then covers the signal event of the command (SIGNAL_EVENT requested), one
// execution each, always with exactly one profiling record:
//   5. add_one,      16 groups, application event A signals
//   6. add_one,       8 groups, event updated to application event B, waited on B
//   7. add_one,       4 groups, after a rejected update (invalid command id), waited on B
// The signal event is never updated to nullptr: the extension requires the new event to match
// the type, scope and flags of the command's source event, and BMG crashes on it (SIGSEGV).
// The tool's report must show the updated group count, kernel name and group size. Exit status 77 means the driver does not support the extension.

#include <level_zero/ze_api.h>

#include <cstdint>
#include <cstring>
#include <iostream>
#include <string>
#include <vector>

#include "utils/ze_utils.h"

constexpr int DATA_SIZE = 64;  // number of int elements
// Bounded waits: a lost signal fails the test (ZE_RESULT_NOT_READY) instead of hanging CI
constexpr uint64_t kWaitNs = 30ull * 1000 * 1000 * 1000;

#define ZE_CHECK(call)                                                               \
  do {                                                                               \
    ze_result_t _res = (call);                                                       \
    if (_res != ZE_RESULT_SUCCESS) {                                                 \
      std::cerr << "ERROR: " << __FILE__ << ":" << __LINE__ << ": " << #call << " failed with error 0x" << std::hex << _res \
                << std::dec << std::endl;                                            \
      return 1;                                                                      \
    }                                                                                \
  } while (0)

enum class Support { kYes, kNo, kError };

// The sample needs version 1.1 (command id with kernels) and every mutation it performs.
// kNo: the extension, its version or a device flag is absent (the test is skipped).
// kError: a query itself failed, which is a failure of the test, not a missing feature.
static Support QueryMutableCommandList(ze_driver_handle_t driver, ze_device_handle_t device) {
  uint32_t count = 0;
  if (zeDriverGetExtensionProperties(driver, &count, nullptr) != ZE_RESULT_SUCCESS) {
    std::cerr << "ERROR: zeDriverGetExtensionProperties failed" << std::endl;
    return Support::kError;
  }
  std::vector<ze_driver_extension_properties_t> extensions(count);
  if (zeDriverGetExtensionProperties(driver, &count, extensions.data()) != ZE_RESULT_SUCCESS) {
    std::cerr << "ERROR: zeDriverGetExtensionProperties failed" << std::endl;
    return Support::kError;
  }
  bool found = false;
  for (const auto& extension : extensions) {
    if (strcmp(extension.name, ZE_MUTABLE_COMMAND_LIST_EXP_NAME) == 0) {
      if (extension.version < ZE_MUTABLE_COMMAND_LIST_EXP_VERSION_1_1) {
        std::cout << "Mutable command list extension version is older than 1.1" << std::endl;
        return Support::kNo;
      }
      found = true;
    }
  }
  if (!found) {
    std::cout << "Mutable command list extension not available on this driver" << std::endl;
    return Support::kNo;
  }

  // What the device lets a command list mutate
  ze_mutable_command_list_exp_properties_t mutable_props = {
      ZE_STRUCTURE_TYPE_MUTABLE_COMMAND_LIST_EXP_PROPERTIES, nullptr, 0, 0};
  ze_device_properties_t props = {ZE_STRUCTURE_TYPE_DEVICE_PROPERTIES, &mutable_props};
  if (zeDeviceGetProperties(device, &props) != ZE_RESULT_SUCCESS) {
    std::cerr << "ERROR: zeDeviceGetProperties failed" << std::endl;
    return Support::kError;
  }
  const ze_mutable_command_exp_flags_t needed =
      ZE_MUTABLE_COMMAND_EXP_FLAG_GROUP_COUNT | ZE_MUTABLE_COMMAND_EXP_FLAG_GROUP_SIZE |
      ZE_MUTABLE_COMMAND_EXP_FLAG_KERNEL_INSTRUCTION | ZE_MUTABLE_COMMAND_EXP_FLAG_KERNEL_ARGUMENTS |
      ZE_MUTABLE_COMMAND_EXP_FLAG_SIGNAL_EVENT;
  if ((mutable_props.mutableCommandFlags & needed) != needed) {
    std::cout << "Device does not support every mutation the test needs (flags 0x" << std::hex
              << mutable_props.mutableCommandFlags << ", need 0x" << needed << std::dec << ")"
              << std::endl;
    return Support::kNo;
  }
  return Support::kYes;
}

int main() {
  if (zeInit(ZE_INIT_FLAG_GPU_ONLY) != ZE_RESULT_SUCCESS) {
    std::cerr << "ERROR: Failed to initialize Level Zero" << std::endl;
    return 1;
  }
  ze_device_handle_t device = utils::ze::GetGpuDevice();
  ze_driver_handle_t driver = utils::ze::GetGpuDriver();
  if (device == nullptr || driver == nullptr) {
    std::cerr << "ERROR: Unable to find GPU device" << std::endl;
    return 1;
  }
  Support support = QueryMutableCommandList(driver, device);
  if (support == Support::kError) {
    return 1;
  }
  if (support == Support::kNo) {
    return 77;
  }

  std::string kernel_path = utils::GetExecutablePath();
  if (!kernel_path.empty() && kernel_path.back() != '/') {
    kernel_path += '/';
  }
  kernel_path += "graph_kernels.spv";
  std::vector<uint8_t> binary = utils::LoadBinaryFile(kernel_path);
  if (binary.empty()) {
    std::cerr << "ERROR: Unable to load kernel module: " << kernel_path << std::endl;
    return 1;
  }

  ze_context_handle_t context = utils::ze::GetContext(driver);
  if (context == nullptr) {
    std::cerr << "ERROR: Failed to get Level Zero context" << std::endl;
    return 1;
  }

  ze_module_desc_t module_desc = {ZE_STRUCTURE_TYPE_MODULE_DESC, nullptr, ZE_MODULE_FORMAT_IL_SPIRV,
                                  static_cast<uint32_t>(binary.size()), binary.data(), nullptr,
                                  nullptr};
  ze_module_handle_t module = nullptr;
  ZE_CHECK(zeModuleCreate(context, device, &module_desc, &module, nullptr));

  ze_kernel_handle_t add_one = nullptr;
  ze_kernel_handle_t multiply_two = nullptr;
  ze_kernel_desc_t add_desc = {ZE_STRUCTURE_TYPE_KERNEL_DESC, nullptr, 0, "add_one"};
  ze_kernel_desc_t mul_desc = {ZE_STRUCTURE_TYPE_KERNEL_DESC, nullptr, 0, "multiply_two"};
  ZE_CHECK(zeKernelCreate(module, &add_desc, &add_one));
  ZE_CHECK(zeKernelCreate(module, &mul_desc, &multiply_two));

  void* buf = nullptr;
  ze_device_mem_alloc_desc_t dev_desc = {ZE_STRUCTURE_TYPE_DEVICE_MEM_ALLOC_DESC, nullptr, 0, 0};
  ze_host_mem_alloc_desc_t host_desc = {ZE_STRUCTURE_TYPE_HOST_MEM_ALLOC_DESC, nullptr, 0};
  ZE_CHECK(zeMemAllocShared(context, &dev_desc, &host_desc, DATA_SIZE * sizeof(int), 64, device,
                            &buf));
  int count = DATA_SIZE;
  for (ze_kernel_handle_t kernel : {add_one, multiply_two}) {
    ZE_CHECK(zeKernelSetArgumentValue(kernel, 0, sizeof(void*), &buf));
    ZE_CHECK(zeKernelSetArgumentValue(kernel, 1, sizeof(int), &count));
    ZE_CHECK(zeKernelSetGroupSize(kernel, 1, 1, 1));
  }

  // A mutable command list is a regular command list whose desc chains a mutable list desc
  ze_mutable_command_list_exp_desc_t mutable_desc = {
      ZE_STRUCTURE_TYPE_MUTABLE_COMMAND_LIST_EXP_DESC, nullptr, 0};
  ze_command_list_desc_t list_desc = {ZE_STRUCTURE_TYPE_COMMAND_LIST_DESC, &mutable_desc, 0, 0};
  ze_command_list_handle_t list = nullptr;
  ZE_CHECK(zeCommandListCreate(context, device, &list_desc, &list));

  ze_command_queue_desc_t queue_desc = {ZE_STRUCTURE_TYPE_COMMAND_QUEUE_DESC, nullptr, 0, 0, 0,
                                        ZE_COMMAND_QUEUE_MODE_ASYNCHRONOUS,
                                        ZE_COMMAND_QUEUE_PRIORITY_NORMAL};
  ze_command_queue_handle_t queue = nullptr;
  ZE_CHECK(zeCommandQueueCreate(context, device, &queue_desc, &queue));

  // The command id is requested right before the command is appended
  ze_mutable_command_id_exp_desc_t id_desc = {
      ZE_STRUCTURE_TYPE_MUTABLE_COMMAND_ID_EXP_DESC, nullptr,
      ZE_MUTABLE_COMMAND_EXP_FLAG_GROUP_COUNT | ZE_MUTABLE_COMMAND_EXP_FLAG_GROUP_SIZE |
          ZE_MUTABLE_COMMAND_EXP_FLAG_KERNEL_ARGUMENTS |
          ZE_MUTABLE_COMMAND_EXP_FLAG_KERNEL_INSTRUCTION};
  ze_kernel_handle_t kernels[2] = {add_one, multiply_two};
  uint64_t command_id = 0;
  ZE_CHECK(zeCommandListGetNextCommandIdWithKernelsExp(list, &id_desc, 2, kernels, &command_id));

  ze_group_count_t groups = {DATA_SIZE / 2, 1, 1};
  ZE_CHECK(zeCommandListAppendLaunchKernel(list, add_one, &groups, nullptr, 0, nullptr));
  ZE_CHECK(zeCommandListClose(list));

  auto execute = [&](const char* what) {
    ze_result_t result = zeCommandQueueExecuteCommandLists(queue, 1, &list, nullptr);
    if (result == ZE_RESULT_SUCCESS) {
      result = zeCommandQueueSynchronize(queue, kWaitNs);
    }
    std::cout << what << (result == ZE_RESULT_SUCCESS ? " done" : " FAILED") << std::endl;
    return result == ZE_RESULT_SUCCESS;
  };

  std::cout << "Target device: " << utils::ze::GetDeviceName(device) << std::endl;
  if (!execute("1. add_one, group count 32")) return 1;

  // Updates need the list to have finished executing, and close it afterwards
  ze_group_count_t new_groups = {DATA_SIZE, 1, 1};
  ze_mutable_group_count_exp_desc_t count_desc = {ZE_STRUCTURE_TYPE_MUTABLE_GROUP_COUNT_EXP_DESC,
                                                  nullptr, command_id, &new_groups};
  ze_mutable_commands_exp_desc_t update = {ZE_STRUCTURE_TYPE_MUTABLE_COMMANDS_EXP_DESC,
                                           &count_desc, 0};
  ZE_CHECK(zeCommandListUpdateMutableCommandsExp(list, &update));
  ZE_CHECK(zeCommandListClose(list));
  if (!execute("2. add_one, group count 64")) return 1;

  ZE_CHECK(zeCommandListUpdateMutableCommandKernelsExp(list, 1, &command_id, &multiply_two));
  // The spec leaves the new kernel's group size and arguments undefined until they are set
  // again through the command: a driver may read the ones of the previous kernel, or none.
  ze_mutable_kernel_argument_exp_desc_t arg1_desc = {
      ZE_STRUCTURE_TYPE_MUTABLE_KERNEL_ARGUMENT_EXP_DESC, nullptr, command_id, 1, sizeof(int),
      &count};
  ze_mutable_kernel_argument_exp_desc_t arg0_desc = {
      ZE_STRUCTURE_TYPE_MUTABLE_KERNEL_ARGUMENT_EXP_DESC, &arg1_desc, command_id, 0,
      sizeof(void*), &buf};
  ze_mutable_group_size_exp_desc_t size1_desc = {ZE_STRUCTURE_TYPE_MUTABLE_GROUP_SIZE_EXP_DESC,
                                                 &arg0_desc, command_id, 1, 1, 1};
  ze_mutable_commands_exp_desc_t switch_update = {ZE_STRUCTURE_TYPE_MUTABLE_COMMANDS_EXP_DESC,
                                                  &size1_desc, 0};
  ZE_CHECK(zeCommandListUpdateMutableCommandsExp(list, &switch_update));
  ZE_CHECK(zeCommandListClose(list));
  if (!execute("3. multiply_two, group count 64")) return 1;

  // Same work items, in groups of 2: the reported group size must follow
  ze_group_count_t half_groups = {DATA_SIZE / 2, 1, 1};
  ze_mutable_group_size_exp_desc_t size_desc = {ZE_STRUCTURE_TYPE_MUTABLE_GROUP_SIZE_EXP_DESC,
                                                nullptr, command_id, 2, 1, 1};
  ze_mutable_group_count_exp_desc_t half_desc = {ZE_STRUCTURE_TYPE_MUTABLE_GROUP_COUNT_EXP_DESC,
                                                 &size_desc, command_id, &half_groups};
  ze_mutable_commands_exp_desc_t resize = {ZE_STRUCTURE_TYPE_MUTABLE_COMMANDS_EXP_DESC,
                                           &half_desc, 0};
  ZE_CHECK(zeCommandListUpdateMutableCommandsExp(list, &resize));
  ZE_CHECK(zeCommandListClose(list));
  if (!execute("4. multiply_two, group count 32, group size 2")) return 1;

  // ---- Signal event mutation, on a list of its own ----
  ze_command_list_handle_t list2 = nullptr;
  ZE_CHECK(zeCommandListCreate(context, device, &list_desc, &list2));

  ze_event_pool_desc_t pool_desc = {ZE_STRUCTURE_TYPE_EVENT_POOL_DESC, nullptr,
                                    ZE_EVENT_POOL_FLAG_HOST_VISIBLE, 2};
  ze_event_pool_handle_t pool = nullptr;
  ZE_CHECK(zeEventPoolCreate(context, &pool_desc, 0, nullptr, &pool));
  ze_event_handle_t events[2] = {nullptr, nullptr};
  for (uint32_t i = 0; i < 2; i++) {
    ze_event_desc_t event_desc = {ZE_STRUCTURE_TYPE_EVENT_DESC, nullptr, i,
                                  ZE_EVENT_SCOPE_FLAG_HOST, ZE_EVENT_SCOPE_FLAG_HOST};
    ZE_CHECK(zeEventCreate(pool, &event_desc, &events[i]));
  }

  // GROUP_COUNT tells the runs apart in the report; SIGNAL_EVENT is what is under test
  ze_mutable_command_id_exp_desc_t id_desc2 = {
      ZE_STRUCTURE_TYPE_MUTABLE_COMMAND_ID_EXP_DESC, nullptr,
      ZE_MUTABLE_COMMAND_EXP_FLAG_GROUP_COUNT | ZE_MUTABLE_COMMAND_EXP_FLAG_SIGNAL_EVENT};
  uint64_t command_id2 = 0;
  ZE_CHECK(zeCommandListGetNextCommandIdExp(list2, &id_desc2, &command_id2));
  ze_group_count_t groups2 = {16, 1, 1};
  ZE_CHECK(zeCommandListAppendLaunchKernel(list2, add_one, &groups2, events[0], 0, nullptr));
  ZE_CHECK(zeCommandListClose(list2));

  // Runs list2 and waits for the application event when there is one
  auto execute2 = [&](const char* what, ze_event_handle_t event) {
    ze_result_t result = ZE_RESULT_SUCCESS;
    if (event != nullptr) {
      result = zeEventHostReset(event);
    }
    if (result == ZE_RESULT_SUCCESS) {
      result = zeCommandQueueExecuteCommandLists(queue, 1, &list2, nullptr);
    }
    if (result == ZE_RESULT_SUCCESS && event != nullptr) {
      result = zeEventHostSynchronize(event, kWaitNs);
    }
    if (result == ZE_RESULT_SUCCESS) {
      result = zeCommandQueueSynchronize(queue, kWaitNs);
    }
    std::cout << what << (result == ZE_RESULT_SUCCESS ? " done" : " FAILED") << std::endl;
    return result == ZE_RESULT_SUCCESS;
  };
  auto update_count = [&](uint32_t x) {
    ze_group_count_t gc = {x, 1, 1};
    ze_mutable_group_count_exp_desc_t gc_desc = {ZE_STRUCTURE_TYPE_MUTABLE_GROUP_COUNT_EXP_DESC,
                                                 nullptr, command_id2, &gc};
    ze_mutable_commands_exp_desc_t up = {ZE_STRUCTURE_TYPE_MUTABLE_COMMANDS_EXP_DESC, &gc_desc, 0};
    return zeCommandListUpdateMutableCommandsExp(list2, &up);
  };
  auto set_signal = [&](ze_event_handle_t event) {
    return zeCommandListUpdateMutableCommandSignalEventExp(list2, command_id2, event);
  };

  if (!execute2("5. add_one, group count 16, event A", events[0])) return 1;

  ZE_CHECK(set_signal(events[1]));
  ZE_CHECK(update_count(8));
  ZE_CHECK(zeCommandListClose(list2));
  if (!execute2("6. add_one, group count 8, event B", events[1])) return 1;

  // An update the driver rejects must neither break the list nor change what is reported
  ze_result_t rejected =
      zeCommandListUpdateMutableCommandSignalEventExp(list2, command_id2 + 1000, events[0]);
  if (rejected == ZE_RESULT_SUCCESS) {
    std::cerr << "ERROR: update of an invalid command id was accepted" << std::endl;
    return 1;
  }
  std::cout << "rejected update returned 0x" << std::hex << rejected << std::dec << std::endl;
  ZE_CHECK(update_count(4));
  ZE_CHECK(zeCommandListClose(list2));
  if (!execute2("7. add_one, group count 4, after a rejected update", events[1])) return 1;

  zeCommandListDestroy(list2);
  zeEventDestroy(events[1]);
  zeEventDestroy(events[0]);
  zeEventPoolDestroy(pool);
  zeCommandQueueDestroy(queue);
  zeCommandListDestroy(list);
  zeMemFree(context, buf);
  zeKernelDestroy(multiply_two);
  zeKernelDestroy(add_one);
  zeModuleDestroy(module);
  zeContextDestroy(context);
  return 0;
}
