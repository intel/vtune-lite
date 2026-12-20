#!/usr/bin/env python3
# ==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

"""--skip-def-analysis is rejected where no kernel is disassembled.

The option needs EU stall sampling or --capture-assembly (FinalizeParse, vtune_lite.cc).
Without either, vtune-lite must exit non-zero with its "[ERROR] Option
--skip-def-analysis requires ..." message before it starts the application. Runs
`true` as the application, so it needs no GPU: the command line is rejected first.

Usage: skip_def_analysis_cli_test.py <vtune-lite>
"""

import subprocess
import sys

EXPECTED = "[ERROR] Option --skip-def-analysis requires"

# Command lines that disassemble no kernel, so the option must be rejected.
REJECTED = [
    ["--skip-def-analysis"],
    ["-c", "--skip-def-analysis"],
    ["-d", "--skip-def-analysis"],
]


def main():
    if len(sys.argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    vtune_lite = sys.argv[1]

    failed = False
    for options in REJECTED:
        command = [vtune_lite] + options + ["true"]
        result = subprocess.run(command, capture_output=True, text=True, timeout=120)
        label = " ".join(options)
        if result.returncode == 0 or EXPECTED not in result.stderr:
            print(f"[ERROR] '{label}': exit {result.returncode}, expected a non-zero exit "
                  f"and '{EXPECTED}'; stderr: {result.stderr.strip()}", file=sys.stderr)
            failed = True
        else:
            print(f"[INFO] '{label}': rejected as expected")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
