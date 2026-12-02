//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================
//
// Source of test/cpp_test/gemm_stall_sampling/gemm_multi.spv: one module holding six
// kernels (scenarios 2-4), and of gemm_multi_capture.spv, which the --capture-source
// test builds from it at test-build time. Every statement sits on the line and column
// the checked-in module's line table records, so a rebuild reproduces it; see README.md.
//
// Each kernel computes c = a * b for size x size matrices (one work item per element
// of c), scaled or offset so that a kernel handed another's code gives a wrong result:
//
//   GEMM         1x
//   GEMM_Tiled   1x, through TILE_SIZE x TILE_SIZE tiles in local memory
//   GEMM_Scaled  2x
//   GEMM_Bias    1x plus bias[column]
//   GEMM_Extra   5x
//   GEMM_Call    7x (GEMM_HELPER_SCALE), through gemm_helper_accumulate() in
//                gemm_helper.h, so its line table spans two files
//
// The expected values are the KernelSpecs in test/cpp_test/gemm_stall_sampling/main.cc.

#define TILE_SIZE 16

#include "gemm_helper.h"

// Keep every kernel on its line when editing this file. The checked-in gemm_multi.spv
// was built from it, and the line table in that module, which is what the stall
// report's Source column shows, records where each statement is. Moving code means
// rebuilding gemm_multi.spv (README.md) and updating whatever names a line, such as
// the line numbers check_outfiles.py may expect.

// The plain GEMM, as in gemm_single.cl. Having GEMM in two modules is what lets
// scenario 3 check that same-named kernels of different modules are kept apart.
__kernel void GEMM(__global float* a, __global float* b, __global float* c, int size) {
  int j = get_global_id(0);
  int i = get_global_id(1);
  float sum = 0.0f;
  for (int k = 0; k < size; ++k) {
    sum += a[i * size + k] * b[k * size + j];
  }
  c[i * size + j] = sum;
}

// Launched with a TILE_SIZE x TILE_SIZE work group; size must be a multiple of
// TILE_SIZE. Each work group stages one tile of a and one of b in local memory per
// step, so its stalls differ from the other kernels' (barriers, SLM loads).
//
__kernel void GEMM_Tiled(__global float* a, __global float* b, __global float* c, int size) {
  __local float tile_a[TILE_SIZE][TILE_SIZE];
  __local float tile_b[TILE_SIZE][TILE_SIZE];

  int lx = get_local_id(0);
  int ly = get_local_id(1);
  int x = get_global_id(0);
  int y = get_global_id(1);

  float sum = 0.0f;
  for (int t = 0; t < size / TILE_SIZE; ++t) {
    tile_a[ly][lx] = a[y * size + (t * TILE_SIZE + lx)];
    tile_b[ly][lx] = b[(t * TILE_SIZE + ly) * size + x];
    barrier(CLK_LOCAL_MEM_FENCE);

    for (int k = 0; k < TILE_SIZE; ++k) {
      sum += tile_a[ly][k] * tile_b[k][lx];
    }
    barrier(CLK_LOCAL_MEM_FENCE);
  }

  c[y * size + x] = sum;
}

// 2x the plain result.
__kernel void GEMM_Scaled(__global float* a, __global float* b, __global float* c, int size) {
  int j = get_global_id(0);
  int i = get_global_id(1);
  float sum = 0.0f;
  for (int k = 0; k < size; ++k) {
    sum += a[i * size + k] * b[k * size + j];
  }
  c[i * size + j] = 2.0f * sum;
}

// The plain result plus bias[column]; its 4th buffer argument moves 'size' to index 4.
__kernel void GEMM_Bias(__global float* a, __global float* b, __global float* c,
                        __global const float* bias, int size) {
  int j = get_global_id(0);
  int i = get_global_id(1);
  float sum = 0.0f;
  for (int k = 0; k < size; ++k) {
    sum += a[i * size + k] * b[k * size + j];
  }
  c[i * size + j] = sum + bias[j];
}

// 5x the plain result. Scenario 4 never creates it, so it stays in the module binary
// without being launched: present in the module, absent from the run.
//
__kernel void GEMM_Extra(__global float* a, __global float* b, __global float* c, int size) {
  int j = get_global_id(0);
  int i = get_global_id(1);
  float sum = 0.0f;
  for (int k = 0; k < size; ++k) {
    sum += a[i * size + k] * b[k * size + j];
  }
  c[i * size + j] = 5.0f * sum;
}

// GEMM_HELPER_SCALE (7x) the plain result, by calling a device function defined in
// another source file. The device compiler inlines the call, so the kernel's
// line-number program interleaves rows of this file with rows of gemm_helper.h -
// the shape a real SYCL kernel has, and what catches a tool that hands every kernel
// of a module the same source lines.
//
__kernel void GEMM_Call(__global float* a, __global float* b, __global float* c, int size) {
  int j = get_global_id(0);
  int i = get_global_id(1);
  float sum = 0.0f;
  for (int k = 0; k < size; ++k) {
    sum = gemm_helper_accumulate(sum, a[i * size + k], b[k * size + j]);
  }
  c[i * size + j] = sum;
}
