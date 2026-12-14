//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

#include <math.h>
#include <string.h>

#include <algorithm>
#include <chrono>
#include <iostream>
#include <vector>

#include <CL/cl.h>
#include <CL/cl_ext.h>

#include "utils/cl_utils.h"

// cl_intel_device_attribute_query, absent from older OpenCL headers
#ifndef CL_DEVICE_IP_VERSION_INTEL
#define CL_DEVICE_IP_VERSION_INTEL 0x4250
#endif

#define A_VALUE 0.128f
#define B_VALUE 0.256f
#define MAX_EPS 1.0e-4f

const char* kKernelSource =
  "__kernel void GEMM(__global float* a, __global float* b,\n"
  "                   __global float* c, unsigned size) {\n"
  "  int j = get_global_id(0);\n"
  "  int i = get_global_id(1);\n"
  "  float sum = 0.0f;\n"
  "  for (unsigned k = 0; k < size; ++k) {\n"
  "    sum += a[i * size + k] * b[k * size + j];\n"
  "  }\n"
  "  c[i * size + j] = sum;\n"
  "}\n"
  // Created with CL_GEMM_CREATE_ALL_KERNELS, never launched: --capture-assembly records
  // a kernel at its creation (see check_asm.py)
  "__kernel void Unlaunched(__global float* c) {\n"
  "  c[get_global_id(0)] = 0.0f;\n"
  "}";

static float Check(const std::vector<float>& a, float value) {
  VTUNE_LITE_ASSERT(value > MAX_EPS);

  float eps = 0.0f;
  for (size_t i = 0; i < a.size(); ++i) {
    eps += fabs((a[i] - value) / value);
  }

  return eps / a.size();
}

static float RunAndCheck(cl_kernel kernel, cl_command_queue queue,
                         const std::vector<float>& a,
                         const std::vector<float>& b,
                         std::vector<float>& c,
                         unsigned size, float expected_result) {
  VTUNE_LITE_ASSERT(kernel != nullptr && queue != nullptr);
  
  VTUNE_LITE_ASSERT(size > 0);
  VTUNE_LITE_ASSERT(a.size() == size * size);
  VTUNE_LITE_ASSERT(b.size() == size * size);
  VTUNE_LITE_ASSERT(c.size() == size * size);

  cl_int status = CL_SUCCESS;    
  cl_context context = utils::cl::GetContext(kernel);
  VTUNE_LITE_ASSERT(context != nullptr);

  cl_mem dev_a = clCreateBuffer(context, CL_MEM_READ_ONLY,
                                a.size() * sizeof(float),
                                nullptr, &status);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS && dev_a != nullptr);
  cl_mem dev_b = clCreateBuffer(context, CL_MEM_READ_ONLY,
                                b.size() * sizeof(float),
                                nullptr, &status);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS && dev_b != nullptr);
  cl_mem dev_c = clCreateBuffer(context, CL_MEM_WRITE_ONLY,
                                c.size() * sizeof(float),
                                nullptr, &status);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS && dev_c != nullptr);

  status = clEnqueueWriteBuffer(queue, dev_a, CL_FALSE, 0,
                                a.size() * sizeof(float),
                                a.data(), 0, nullptr, nullptr);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  status = clEnqueueWriteBuffer(queue, dev_b, CL_FALSE, 0,
                                b.size() * sizeof(float),
                                b.data(), 0, nullptr, nullptr);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);

  status = clSetKernelArg(kernel, 0, sizeof(cl_mem), &dev_a);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  status = clSetKernelArg(kernel, 1, sizeof(cl_mem), &dev_b);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  status = clSetKernelArg(kernel, 2, sizeof(cl_mem), &dev_c);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  status = clSetKernelArg(kernel, 3, sizeof(unsigned), &size);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);

  size_t global_work_size[]{size, size};
  cl_event event = nullptr;
  status = clEnqueueNDRangeKernel(queue, kernel, 2, nullptr, global_work_size,
                                  nullptr, 0, nullptr, &event);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  status = clFinish(queue);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);

  status = clEnqueueReadBuffer(queue, dev_c, CL_TRUE, 0,
                               c.size() * sizeof(float),
                               c.data(), 0, nullptr, nullptr);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);

  status = clReleaseMemObject(dev_a);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  status = clReleaseMemObject(dev_b);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  status = clReleaseMemObject(dev_c);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  
  cl_ulong start = 0, end = 0;
  status = clGetEventProfilingInfo(event, CL_PROFILING_COMMAND_START,
                                   sizeof(cl_ulong), &start, nullptr);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  status = clGetEventProfilingInfo(event, CL_PROFILING_COMMAND_END,
                                   sizeof(cl_ulong), &end, nullptr);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);

  status = clReleaseEvent(event);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);

  double time = static_cast<double>(end - start) / NSEC_IN_SEC;
  std::cout << "Matrix multiplication time: " << time <<
    " sec" << std::endl;

  return Check(c, expected_result);
}

static void Compute(cl_device_id device, const std::vector<float>& a,
                    const std::vector<float>& b, std::vector<float>& c,
                    unsigned size, unsigned repeat_count,
                    float expected_result, bool aot) {
  VTUNE_LITE_ASSERT(device != nullptr);
  cl_int status = CL_SUCCESS;

  cl_context context = clCreateContext(nullptr, 1, &device, nullptr,
                                       nullptr, &status);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS && context != nullptr);

  cl_queue_properties props[] = { CL_QUEUE_PROPERTIES,
                                  CL_QUEUE_PROFILING_ENABLE, 0 };
  cl_command_queue queue = clCreateCommandQueueWithProperties(
    context, device, props, &status);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS && queue != nullptr);

  cl_program program = nullptr;
  const char* build_options = nullptr;
  if (aot) {
    // ocloc's fat binary of gemm_single.spv, built next to the executable (see
    // CMakeLists.txt). Its line info was compiled in.
    std::vector<uint8_t> binary =
        utils::LoadBinaryFile(utils::GetExecutablePath() + "gemm_single.aot");
    VTUNE_LITE_ASSERT(!binary.empty());
    const uint8_t* data = binary.data();
    const size_t binary_size = binary.size();
    program = clCreateProgramWithBinary(context, 1, &device, &binary_size, &data,
                                        nullptr, &status);
  } else {
    program = clCreateProgramWithSource(context, 1, &kKernelSource, nullptr, &status);
    // Kernel line info comes from the runtime build options, not the host build:
    // -gline-tables-only emits .debug_line, -s names the source built from a string.
    build_options = "-gline-tables-only -s cl_gemm_kernel.cl";
  }
  VTUNE_LITE_ASSERT(status == CL_SUCCESS && program != nullptr);
  status = clBuildProgram(program, 1, &device, build_options, nullptr, nullptr);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);

  cl_kernel kernel = nullptr;
  std::vector<cl_kernel> unlaunched_kernels;
  if (!utils::GetEnv("CL_GEMM_CREATE_ALL_KERNELS").empty()) {
    // Every kernel of the program at once: GEMM, and the ones never launched
    cl_uint count = 0;
    status = clCreateKernelsInProgram(program, 0, nullptr, &count);
    VTUNE_LITE_ASSERT(status == CL_SUCCESS && count > 0);
    std::vector<cl_kernel> kernels(count, nullptr);
    status = clCreateKernelsInProgram(program, count, kernels.data(), nullptr);
    VTUNE_LITE_ASSERT(status == CL_SUCCESS);
    for (cl_kernel created : kernels) {
      if (utils::cl::GetKernelName(created) == "GEMM") {
        kernel = created;
      } else {
        unlaunched_kernels.push_back(created);
      }
    }
  } else {
    kernel = clCreateKernel(program, "GEMM", &status);
    VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  }
  VTUNE_LITE_ASSERT(kernel != nullptr);

  for (unsigned i = 0; i < repeat_count; ++i) {
    if (i == 0) { // Enable data collection for the first iteration
      utils::SetEnv("VTUNE_LITE_ENABLE_COLLECTION", "1");
    }

    float eps = RunAndCheck(kernel, queue, a, b, c, size, expected_result);
    std::cout << "Results are " << ((eps < MAX_EPS) ? "" : "IN") <<
      "CORRECT with accuracy: " << eps << std::endl;

    if (i == 0) { // Disable data collection for the rest iterations
      utils::SetEnv("VTUNE_LITE_ENABLE_COLLECTION", "");
    }
  }

  status = clReleaseKernel(kernel);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  for (cl_kernel unlaunched : unlaunched_kernels) {
    status = clReleaseKernel(unlaunched);
    VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  }
  status = clReleaseProgram(program);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  status = clReleaseCommandQueue(queue);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
  status = clReleaseContext(context);
  VTUNE_LITE_ASSERT(status == CL_SUCCESS);
}

// The device's IP version (CL_DEVICE_IP_VERSION_INTEL), 0 if the runtime does not give it
static cl_uint GetIpVersion(cl_device_id device) {
  cl_uint ip_version = 0;
  if (clGetDeviceInfo(device, CL_DEVICE_IP_VERSION_INTEL, sizeof(ip_version), &ip_version,
                      nullptr) != CL_SUCCESS) {
    return 0;
  }
  return ip_version;
}

// PVC: IP version 12.60 or 12.61, any revision (the low 14 bits)
static bool IsPvc(cl_uint ip_version) {
  const cl_uint major_minor = ip_version & ~0x3FFFu;
  return major_minor == 0x030f0000u || major_minor == 0x030f4000u;
}

int main(int argc, char* argv[]) {
  cl_device_type type = CL_DEVICE_TYPE_GPU;
  if (argc > 1 && strcmp(argv[1], "cpu") == 0) {
    type = CL_DEVICE_TYPE_CPU;
  }

  // Exit status 77: the test harness reports the test as skipped on this platform
  cl_device_id device = utils::cl::GetIntelDevice(type);
  if (device == nullptr) {
    std::cout << "Unable to find target device" << std::endl;
    return 77;
  }
  if (!utils::GetEnv("CL_GEMM_SKIP_ON_PVC").empty() && IsPvc(GetIpVersion(device))) {
    std::cout << "CL_GEMM_SKIP_ON_PVC is set and the device is a PVC" << std::endl;
    return 77;
  }

  unsigned size = 1024;
  if (argc > 2) {
    size = std::stoul(argv[2]);
  }

  unsigned repeat_count = 4;
  if (argc > 3) {
    repeat_count = std::stoul(argv[3]);
  }

  const bool aot = (argc > 4 && strcmp(argv[4], "aot") == 0);
  if (aot) {
    // The .aot is built only where ocloc knows at least two of its targets (see
    // cpp_test/CMakeLists.txt)
    if (utils::LoadBinaryFile(utils::GetExecutablePath() + "gemm_single.aot").empty()) {
      std::cout << "gemm_single.aot was not built (no ocloc, or too few AOT targets)" << std::endl;
      return 77;
    }
    // The OpenCL collector uses only a zebin built for the device's exact IP version
    const std::vector<cl_uint> aot_ip_versions = {VTUNE_LITE_TEST_AOT_IP_VERSIONS};
    const cl_uint ip_version = GetIpVersion(device);
    if (std::find(aot_ip_versions.begin(), aot_ip_versions.end(), ip_version) ==
        aot_ip_versions.end()) {
      std::cout << "gemm_single.aot has no zebin built for the device's IP version 0x"
                << std::hex << ip_version << std::dec << std::endl;
      return 77;
    }
  }

  std::cout << "OpenCL Matrix Multiplication (matrix size: " << size <<
    " x " << size << ", repeats " << repeat_count << " times)" << std::endl;
  std::cout << "Target device: " << utils::cl::GetDeviceName(device) <<
    std::endl;

  std::vector<float> a(size * size, A_VALUE);
  std::vector<float> b(size * size, B_VALUE);
  std::vector<float> c(size * size, 0.0f);

  auto start = std::chrono::steady_clock::now();
  float expected_result = A_VALUE * B_VALUE * size;
  Compute(device, a, b, c, size, repeat_count, expected_result, aot);
  auto end = std::chrono::steady_clock::now();
  std::chrono::duration<float> time = end - start;

  std::cout << "Total execution time: " << time.count() << " sec" << std::endl;
  return 0;
}