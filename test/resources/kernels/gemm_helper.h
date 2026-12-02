//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================
//
// Device function called by GEMM_Call in gemm_multi.cl, kept in its own file on
// purpose: GEMM_Call's line-number program then spans two source files
// (gemm_multi.cl and this one), which is what check_outfiles.py's
// multi-file-kernel check and the --capture-source test look for.
//
// Every statement sits on the line and column the checked-in gemm_multi.spv's line
// table records, so a rebuild reproduces it; see README.md.

#ifndef GEMM_HELPER_H
#define GEMM_HELPER_H

// GEMM_Call's result is GEMM_HELPER_SCALE times the plain GEMM result
// (kGemmCall in test/cpp_test/gemm_stall_sampling/main.cc), so a wrong result also
// means the call was not made.
#define GEMM_HELPER_SCALE 7.0f

// One step of the dot product: sum + GEMM_HELPER_SCALE * a_value * b_value.
//
// noinline keeps it a separate function in the SPIR-V. The device compiler (IGC)
// still inlines it into GEMM_Call, which is what puts this file's rows into
// GEMM_Call's line table.
//
// Keep the function on its line when editing this file: the checked-in
// gemm_multi.spv was built from it and its line table records where each statement
// is. Moving code means rebuilding gemm_multi.spv (README.md) and updating whatever
// names a line.
__attribute__((noinline))
float gemm_helper_accumulate(float sum, float a_value, float b_value) {
  float product = a_value * b_value;
  return sum + GEMM_HELPER_SCALE * product;
}

#endif  // GEMM_HELPER_H
