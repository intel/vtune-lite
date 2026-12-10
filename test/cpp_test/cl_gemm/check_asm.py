#==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================
"""Validate the --capture-assembly output of the cl_gemm test (OpenCL).

cl_gemm creates its one OpenCL kernel, GEMM, once. With --capture-assembly the OpenCL
collector writes its record at clCreateKernel, and vtune-lite disassembles it after the
run (DumpKernelAssembly, kernel_asm_writer.h) into the asm directory it reports as
"Kernel assembly is stored in <dir>", which run_test.py passes here with the other
output files. Checks, in each asm directory:

  * exactly one .asm file per device for GEMM, so the kernel was neither missed nor
    recorded twice (e.g. by the CPU collector, or once per sub-device);
  * its Assembly section is not empty;
  * every .asm file has an ELF .bin of the same name beside it (WriteOutKernelBinary).

"// None" in the Assembly section means IGA could not disassemble the kernel: libiga64
is missing, or too old for the GPU. When that is so for every GEMM .asm file, and the
other checks pass, the test is skipped, as gemm_stall_sampling/check_outfiles.py does.

Exits 0 when every check passes, 77 (skipped) when nothing could be disassembled, 1
otherwise.
"""

import argparse
import os
import sys

# Exit code run_test.py reports as Skipped (SKIPPED_RETURN_CODE there)
SKIPPED_RETURN_CODE = 77

# The OpenCL kernel cl_gemm creates, in kKernelSource and in gemm_single.spv
KERNEL = "GEMM"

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


def check_asm_dir(directory):
    """Returns (failure messages, KERNEL .asm files, those IGA could not disassemble).
    The directory passes when there is no failure message."""
    failures = []
    undisassembled = []
    asm_files = sorted(f for f in os.listdir(directory) if f.endswith(".asm"))
    if not asm_files:
        return [f"{directory} holds no .asm file"], [], []

    kernel_files = {}  # device line -> .asm files of KERNEL
    for asm in asm_files:
        path = os.path.join(directory, asm)
        name, device, assembly = read_asm(path)
        if name == KERNEL:
            kernel_files.setdefault(device, []).append(asm)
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

    if not kernel_files:
        failures.append(f"no .asm file for kernel {KERNEL} among {', '.join(asm_files)}")
    for device, files in kernel_files.items():
        if len(files) != 1:
            failures.append(f"{len(files)} .asm files for {KERNEL} on {device}, expected 1: "
                            f"{', '.join(files)}")
    if not failures:
        print(f"[INFO]   {directory}: {len(asm_files)} .asm file(s), {KERNEL} on "
              f"{len(kernel_files)} device(s), each with its ELF .bin")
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

    failed = False
    kernel_asm = []
    undisassembled = []
    for directory in directories:
        print(f"[INFO] Checking {directory}")
        failures, dir_kernel_asm, dir_undisassembled = check_asm_dir(directory)
        for message in failures:
            print(f"[ERROR]  {message}", file=sys.stderr)
            failed = True
        kernel_asm += dir_kernel_asm
        undisassembled += dir_undisassembled
    if failed:
        return 1
    if undisassembled and len(undisassembled) == len(kernel_asm):
        print(f"[INFO] IGA disassembled none of the {len(kernel_asm)} {KERNEL} .asm file(s) "
              f"(each reads '{NO_ASSEMBLY}'); is libiga64 available? The test is skipped.")
        return SKIPPED_RETURN_CODE
    if undisassembled:
        # IGA ran, so a kernel it could not disassemble is a failure
        print(f"[ERROR] {len(undisassembled)} of {len(kernel_asm)} {KERNEL} .asm file(s) "
              f"have no assembly: {', '.join(undisassembled)}", file=sys.stderr)
        return 1
    print(f"[INFO] All checks passed on {len(directories)} asm directory(ies).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
