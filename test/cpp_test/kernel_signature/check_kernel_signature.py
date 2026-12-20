# ==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

# Kernel signature checks, no GPU needed:
#   1. run the unit test of the name stripping (kernel_signature_test);
#   2. check that vtune-lite offers --no-kernel-signature, off by default,
#      and no longer offers --full-kernel-names.

import json
import os
import platform
import subprocess
import sys


def fail(msg):
    print(f"[ERROR] {msg}", file=sys.stderr)
    return 1


def main():
    if len(sys.argv) != 3:
        return fail(f"usage: {sys.argv[0]} <test-bin-dir> <vtune-lite>")
    bin_dir, vtune_lite = sys.argv[1], sys.argv[2]

    name = "kernel_signature_test.exe" if platform.system() == "Windows" else "kernel_signature_test"
    binary = os.path.join(bin_dir, "kernel_signature", name)
    if not os.path.exists(binary):
        return fail(f"{binary} not found")
    status = subprocess.run([binary]).returncode
    if status != 0:
        return status

    proc = subprocess.run([vtune_lite, "--print-options-schema"], capture_output=True, text=True)
    if proc.returncode != 0:
        return fail(f"--print-options-schema exited {proc.returncode}\n{proc.stderr}")
    flags = {f["name"]: f for f in json.loads(proc.stdout)["flags"]}
    flag = flags.get("--no-kernel-signature")
    if flag is None:
        return fail("--no-kernel-signature is missing from the options schema")
    if flag.get("default") not in ("false", False):
        return fail(f"--no-kernel-signature must be off by default, default is {flag.get('default')!r}")
    if "--full-kernel-names" in flags:
        return fail("--full-kernel-names must not exist")
    print("[PASSED] kernel_signature")
    return 0


if __name__ == "__main__":
    sys.exit(main())
