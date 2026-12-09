//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================
//
// Source of test/cpp_test/gemm_stall_sampling/gemm_single.spv: a module holding exactly
// one kernel (scenario 1). Every statement sits on the line and column the checked-in
// module's line table records, so a rebuild keeps those locations; see README.md.

// c = a * b for size x size matrices, one work item per element of c.
__kernel void GEMM(__global float* a, __global float* b, __global float* c, int size) {
  int j = get_global_id(0);
  int i = get_global_id(1);
  float sum = 0.0f;
  for (int k = 0; k < size; ++k) {
    sum += a[i * size + k] * b[k * size + j];
  }
  c[i * size + j] = sum;
}
