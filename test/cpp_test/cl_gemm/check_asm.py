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
  * its Assembly section is not empty ("// None" means IGA could not disassemble it);
  * every .asm file has an ELF .bin of the same name beside it (WriteOutKernelBinary).

Exits 0 when every check passes, 1 otherwise.
"""

import argparse
import os
import sys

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
    """Returns a list of failure messages, empty when the directory passes."""
    failures = []
    asm_files = sorted(f for f in os.listdir(directory) if f.endswith(".asm"))
    if not asm_files:
        return [f"{directory} holds no .asm file"]

    kernel_files = {}  # device line -> .asm files of KERNEL
    for asm in asm_files:
        path = os.path.join(directory, asm)
        name, device, assembly = read_asm(path)
        if name == KERNEL:
            kernel_files.setdefault(device, []).append(asm)
            if not assembly or assembly == NO_ASSEMBLY:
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
    return failures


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
    for directory in directories:
        print(f"[INFO] Checking {directory}")
        for message in check_asm_dir(directory):
            print(f"[ERROR]  {message}", file=sys.stderr)
            failed = True
    if failed:
        return 1
    print(f"[INFO] All checks passed on {len(directories)} asm directory(ies).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
