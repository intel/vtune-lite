#==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================
"""Validate the --capture-assembly output of the cl_gemm test (OpenCL).

cl_gemm creates its OpenCL kernel GEMM once, with clCreateKernel. With
CL_GEMM_CREATE_ALL_KERNELS set (in the environment of both cl_gemm and this checker), it
creates all of its program's kernels with clCreateKernelsInProgram instead, and launches
only GEMM. With --capture-assembly the OpenCL collector writes each kernel's record at
its creation, and vtune-lite disassembles it after the run (DumpKernelAssembly,
kernel_asm_writer.h) into the asm directory it reports as "Kernel assembly is stored in
<dir>", which run_test.py passes here with the other output files. Checks, in each asm
directory:

  * exactly one .asm file per device for GEMM, and with CL_GEMM_CREATE_ALL_KERNELS for
    the never-launched kernel too, so no kernel was missed or recorded twice (e.g. by
    the CPU collector, or once per sub-device);
  * their Assembly sections are not empty;
  * every .asm file has an ELF .bin of the same name beside it (WriteOutKernelBinary).

"// None" in the Assembly section means IGA could not disassemble the kernel. When that
is so for every checked .asm file and libiga64 cannot be loaded, and the other checks
pass, the test is skipped. Otherwise IGA ran and refused the kernels, which fails.

Exits 0 when every check passes, 77 (skipped) when nothing could be disassembled for
want of libiga64, 1 otherwise.
"""

import argparse
import ctypes
import os
import sys

# Exit code run_test.py reports as Skipped (SKIPPED_RETURN_CODE there)
SKIPPED_RETURN_CODE = 77

# The OpenCL kernel cl_gemm creates, in kKernelSource and in gemm_single.spv
KERNEL = "GEMM"

# The kKernelSource kernel cl_gemm creates with CL_GEMM_CREATE_ALL_KERNELS, never launched
UNLAUNCHED_KERNEL = "Unlaunched"

# Lines of a .asm file (WriteOutKernelAssembly): "// Mangled name: <name>", then
# "// Device #<id>, pid <pid>, kernel id <id>", and later "// Assembly" followed by
# the instructions, or "// None"
MANGLED_NAME_PREFIX = "// Mangled name: "
DEVICE_PREFIX = "// Device #"
ASSEMBLY_HEADING = "// Assembly"
NO_ASSEMBLY = "// None"


def asm_dirs_from(output_files):
    """The asm directories among (or, with --result-dir, above) the output files."""
    found = []
    for path in output_files:
        candidates = [path]
        # --result-dir: run_test.py passes every file of the result directory instead
        if os.path.isfile(path):
            candidates.append(os.path.dirname(path))
        for candidate in candidates:
            name = os.path.basename(os.path.normpath(candidate))
            if os.path.isdir(candidate) and (name == "asm" or name.startswith("asm.")):
                key = os.path.normcase(os.path.abspath(candidate))
                if key not in found:
                    found.append(key)
    return found


def read_asm(path):
    """(mangled name, device line, first line of the Assembly section), each None if absent."""
    with open(path, encoding="utf-8", errors="replace") as handle:
        lines = handle.read().splitlines()
    name = device = assembly = None
    for index, line in enumerate(lines):
        if name is None and line.startswith(MANGLED_NAME_PREFIX):
            name = line[len(MANGLED_NAME_PREFIX):].strip()
        elif device is None and line.startswith(DEVICE_PREFIX):
            device = line.split(",", 1)[0]
        elif assembly is None and line.strip() == ASSEMBLY_HEADING:
            assembly = lines[index + 1].strip() if index + 1 < len(lines) else ""
    return name, device, assembly


def iga_loadable():
    """Whether libiga64 loads, by the name vtune-lite loads it by (kernel_disassembler.h),
    from the default library search path, with the entry points vtune-lite needs."""
    try:
        iga = ctypes.CDLL("iga64.dll" if os.name == "nt" else "libiga64.so")
    except OSError:
        return False
    return all(hasattr(iga, name) for name in
               ("iga_context_create", "iga_context_release", "iga_context_disassemble"))


def check_asm_dir(directory, kernels):
    """Returns (failure messages, .asm files of the kernels, those IGA could not
    disassemble). The directory passes when there is no failure message."""
    failures = []
    undisassembled = []
    asm_files = sorted(f for f in os.listdir(directory) if f.endswith(".asm"))
    if not asm_files:
        return [f"{directory} holds no .asm file"], [], []

    kernel_files = {}  # (kernel, device line) -> .asm files
    for asm in asm_files:
        path = os.path.join(directory, asm)
        name, device, assembly = read_asm(path)
        if name in kernels:
            kernel_files.setdefault((name, device), []).append(asm)
            if assembly == NO_ASSEMBLY:
                undisassembled.append(asm)
            elif not assembly:
                failures.append(f"{asm} has no assembly")

        binary = path[:-len(".asm")] + ".bin"
        try:
            with open(binary, "rb") as handle:
                magic = handle.read(4)
        except OSError:
            failures.append(f"{asm} has no {os.path.basename(binary)} beside it")
            continue
        if magic != b"\x7fELF":
            failures.append(f"{os.path.basename(binary)} is not an ELF file")

    for kernel in kernels:
        if not any(name == kernel for name, _ in kernel_files):
            failures.append(f"no .asm file for kernel {kernel} among {', '.join(asm_files)}")
    for (kernel, device), files in kernel_files.items():
        if len(files) != 1:
            failures.append(f"{len(files)} .asm files for {kernel} on {device}, expected 1: "
                            f"{', '.join(files)}")
    if not failures:
        devices = {device for _, device in kernel_files}
        print(f"[INFO]   {directory}: {len(asm_files)} .asm file(s), {', '.join(kernels)} on "
              f"{len(devices)} device(s), each with its ELF .bin")
    kernel_asm = [asm for files in kernel_files.values() for asm in files]
    return failures, kernel_asm, undisassembled


def main():
    parser = argparse.ArgumentParser(
        description="Validate cl_gemm --capture-assembly output.")
    parser.add_argument('output_files', nargs='*', help='output files from run_test.py')
    # run_test.py appends the vtune-lite command it ran
    parser.add_argument('--cmd', type=str, nargs=argparse.REMAINDER,
                        help='vtune-lite command that was run')
    args = parser.parse_args()

    if args.cmd and "--capture-assembly" not in args.cmd:
        print("[INFO] Not a --capture-assembly run, nothing to check.")
        return 0

    directories = asm_dirs_from(args.output_files)
    if not directories:
        print("[ERROR] No asm directory among the output files:", file=sys.stderr)
        for path in args.output_files:
            print(f"[ERROR]   {path}", file=sys.stderr)
        if not args.output_files:
            print("[ERROR] run_test.py passed no output files.", file=sys.stderr)
        return 1

    kernels = [KERNEL]
    if os.environ.get("CL_GEMM_CREATE_ALL_KERNELS"):
        kernels.append(UNLAUNCHED_KERNEL)

    failed = False
    kernel_asm = []
    undisassembled = []
    for directory in directories:
        print(f"[INFO] Checking {directory}")
        failures, dir_kernel_asm, dir_undisassembled = check_asm_dir(directory, kernels)
        for message in failures:
            print(f"[ERROR]  {message}", file=sys.stderr)
            failed = True
        kernel_asm += dir_kernel_asm
        undisassembled += dir_undisassembled
    if failed:
        return 1
    if undisassembled and len(undisassembled) == len(kernel_asm) and not iga_loadable():
        print(f"[INFO] IGA disassembled none of the {len(kernel_asm)} .asm file(s) (each "
              f"reads '{NO_ASSEMBLY}'): libiga64 cannot be loaded. The test is skipped.")
        return SKIPPED_RETURN_CODE
    if undisassembled:
        # IGA is there, so a kernel it could not disassemble is a failure
        print(f"[ERROR] {len(undisassembled)} of {len(kernel_asm)} .asm file(s) "
              f"have no assembly: {', '.join(undisassembled)}", file=sys.stderr)
        return 1
    print(f"[INFO] All checks passed on {len(directories)} asm directory(ies).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
