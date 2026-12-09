# Test kernel sources

OpenCL C sources of the prebuilt SPIR-V modules that `test/cpp_test/gemm_stall_sampling`
loads. The modules themselves are checked in beside that test and copied next to its
executable at build time. These sources are here so the kernels can be read, and
rebuilt if one needs to change.

| Source | Module | Used by |
|---|---|---|
| `gemm_single.cl` | `gemm_single.spv` | scenarios 1, 3 |
| `gemm_multi.cl`, `gemm_helper.h` | `gemm_multi.spv` | scenarios 2, 3, 4 |
| `gemm_aux.cl` | `gemm_aux.spv` | scenario 3 |

`gemm_shared.cl`, the source of `gemm_shared.spv` (scenario 5), sits beside the test in
`test/cpp_test/gemm_stall_sampling/`. The comment above `kSharedModule` in its `main.cc`
explains how it is built and checked.

## How these sources relate to the modules

The modules were built on another machine, and these sources were reconstructed from
their debug info. Each function and statement sits on the line and column the module's
line table records. The modules carry line-table debug info only (functions, scopes and
line rows; no local variables or types), and their embedded source paths are absolute
paths on the machine they were built on.

A rebuild with the command below keeps those source locations, but it does not give a
byte-identical module: the debug info and the embedded paths differ, and a few rows are
added on the kernel signature lines.

Keep every statement on its line when editing these files. If you change a kernel,
rebuild its module, commit it, and update whatever names a line.

## Rebuilding a module

Run in this directory (ocloc ships with the GPU driver stack or oneAPI):

    ocloc compile -file gemm_multi.cl -spv_only -options "-g -cl-std=CL2.0" \
        -output gemm_multi -output_no_suffix -out_dir ../../cpp_test/gemm_stall_sampling

- `-g` is needed for source attribution with the ocloc checked here (26.40). With
  `-gline-tables-only`, that ocloc records the main file as `<stdin>`, so the Source
  column cannot name it.
- The embedded source path depends on how ocloc is run. ocloc 26.40 records a relative
  `-file` as given, but the checked-in modules name absolute paths. Check what a rebuild
  recorded before committing it:

      llvm-spirv -to-text gemm_multi.spv -o - | grep -E 'String .*\.(cl|h)"'
