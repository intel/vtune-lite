# Test kernel sources

OpenCL C sources of the SPIR-V modules that `test/cpp_test/gemm_stall_sampling` loads.

| Source | Module | Used by |
|---|---|---|
| `gemm_single.cl` | `gemm_single.spv` (checked in) | scenarios 1, 3 |
| `gemm_multi.cl`, `gemm_helper.h` | `gemm_multi.spv` (checked in) | scenarios 2, 3, 4 |
| `gemm_aux.cl` | `gemm_aux.spv` (checked in) | scenario 3 |
| `gemm_multi.cl`, `gemm_helper.h` | `gemm_multi_capture.spv` (built by the test build) | scenario 6, `gemm_stall_sampling_capture_source` |

`gemm_shared.cl`, the source of `gemm_shared.spv` (scenario 5), sits beside the test in
`test/cpp_test/gemm_stall_sampling/`. The comment above `kSharedModule` in its `main.cc`
explains how it is built and checked.

## Checked-in modules

`gemm_single.spv`, `gemm_multi.spv` and `gemm_aux.spv` are prebuilt and checked in, so
scenarios 1-5 run on machines without an OpenCL compiler. They were built on another
machine, and the sources here were reconstructed from their debug info. Each function
and statement sits on the line and column the module's line table records, and a
rebuild produces the same instructions with the same source locations. Only the
embedded source paths differ, because they name the machine the module was built on.
Keep every statement on its line when editing these files. If you change a kernel,
rebuild its module, commit it and update whatever names a line.

To rebuild one, run in this directory (ocloc ships with the GPU driver stack or oneAPI):

    ocloc compile -file gemm_multi.cl -spv_only -options "-g -cl-std=CL2.0" \
        -output gemm_multi -output_no_suffix -out_dir ../../cpp_test/gemm_stall_sampling

- `-g` is needed for source attribution. `-gline-tables-only` also produces a line
  table, but ocloc then records no file name in it.
- The SPIR-V names `-file` as given, but the device compiler (IGC) does not keep that
  path in its line table. There each file is a bare name (`gemm_multi.cl`,
  `gemm_helper.h`) in directory 0, which DWARF 4 defines as the compile unit's
  `DW_AT_comp_dir`. That directory is the folder of an absolute `-file`, or `.` for a
  relative one, so the path a report shows depends on how the module was built.
  vtune-lite puts the directory in front of the name (`CompilationDirectories` in
  `src/utils/source_resolver.h`).

## The --capture-source module

`--capture-source` copies the source files a kernel's line table names. The checked-in
modules name files that exist only on the machine they were built on. So
`test/cpp_test/gemm_stall_sampling/CMakeLists.txt` compiles `gemm_multi.cl` again at test
build time, with its absolute path, into `gemm_multi_capture.spv`. That module's
compilation directory is then this directory. `GEMM_Call`'s line table spans `gemm_multi.cl` and
`gemm_helper.h`, so the capture copies both whenever GEMM_Call is sampled, and
`check_outfiles.py` requires every file the sampled kernels name.

The tests have to be built where they run, which `test_vtune_lite.py` does. If ocloc is
not found at configure time, cannot compile `gemm_multi.cl` there, or the build is
configured with `-DVTUNE_LITE_OCLOC=OFF`, the module is not built and scenario 6 reports
Skipped. The other scenarios are unaffected.

`gemm_stall_sampling_capture_source_absent` runs `--capture-source` on the checked-in
`gemm_multi.spv` instead. None of its recorded sources exist, so the run must capture
nothing and leave no `src` directory.
