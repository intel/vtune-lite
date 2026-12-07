//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================
//
// Source of gemm_shared.spv, scenario 5 of gemm_stall_sampling. It is not compiled at
// build time: the checked-in .spv is. It is kept here because the stall report's Source
// column names this file and its lines. After changing it, regenerate the .spv with the
// command in the comment above kSharedModule in main.cc.
//
// Three kernels call shared helpers that are not inlined. Built with
// -library-compilation, every helper goes into the module's
// Intel_Symbol_Table_Void_Program, outside every kernel. The call graph is what
// check_outfiles.py expects to find in each kernel's .asm file:
//
//   GEMM_Shared1 -> gemm_shared_dot
//   GEMM_Shared2 -> gemm_shared_dot, gemm_shared_scale
//   GEMM_Shared3 -> gemm_shared_dot, gemm_shared_scale_twice -> gemm_shared_scale
//   (no caller)     gemm_shared_unused
//
// gemm_shared_dot does the whole inner loop, so it is where nearly every stall sample
// lands. The kernels still produce 1x, 2x and 3x the plain GEMM result.

// Called by every kernel.
__attribute__((noinline))
float gemm_shared_dot(__global const float* a, __global const float* b,
                      int row, int col, int size) {
  float sum = 0.0f;
  for (int k = 0; k < size; ++k) {
    sum += a[row * size + k] * b[k * size + col];
  }
  return sum;
}

// Called directly by GEMM_Shared2, and by gemm_shared_scale_twice: GEMM_Shared3 reaches
// it only through another shared function.
__attribute__((noinline))
float gemm_shared_scale(float value, float scale) {
  return value * scale;
}

// Called by GEMM_Shared3. 1.5 * 2 = 3.
__attribute__((noinline))
float gemm_shared_scale_twice(float value) {
  return gemm_shared_scale(gemm_shared_scale(value, 1.5f), 2.0f);
}

// Called by no kernel. It is still in the void program, since library compilation
// keeps every function, but it must never be reported as a callee.
__attribute__((noinline))
float gemm_shared_unused(float value) {
  return value + 1.0f;
}

__kernel void GEMM_Shared1(__global const float* a, __global const float* b,
                           __global float* c, int size) {
  int col = get_global_id(0), row = get_global_id(1);
  c[row * size + col] = gemm_shared_dot(a, b, row, col, size);
}

__kernel void GEMM_Shared2(__global const float* a, __global const float* b,
                           __global float* c, int size) {
  int col = get_global_id(0), row = get_global_id(1);
  c[row * size + col] = gemm_shared_scale(gemm_shared_dot(a, b, row, col, size), 2.0f);
}

__kernel void GEMM_Shared3(__global const float* a, __global const float* b,
                           __global float* c, int size) {
  int col = get_global_id(0), row = get_global_id(1);
  c[row * size + col] = gemm_shared_scale_twice(gemm_shared_dot(a, b, row, col, size));
}
