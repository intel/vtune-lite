# ==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

"""--result-dir layout checks (UNITRACEI-258); run after building the cpp_test workloads.

Processes on different compute nodes can share a result directory and have the same
pid, so vtune-lite writes <result-dir>/[rank_<r>.]<app>.<pid>[.<hostname>]/.
"""

import argparse
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile


WINDOWS = sys.platform == "win32"
EXE = ".exe" if WINDOWS else ""
ROOT = Path(__file__).resolve().parents[1]


def require(condition, message):
    if not condition:
        raise AssertionError(message)


SAFE = re.compile(r"[A-Za-z0-9._-]+")


def sanitize(value, fallback):
    """Mirror of LoggerFactory::SanitizePathComponent for an ASCII value: each
    character outside [A-Za-z0-9._-] becomes '_'. Non-ASCII host names are not
    mirrored: their bytes depend on the platform's encoding (see check_host_suffix)."""
    out = "".join(c if SAFE.fullmatch(c) else "_" for c in value)
    return fallback if out in ("", ".", "..") else out


def run_workload(tool, workload, result_dir):
    result = subprocess.run([str(tool), "--host-timing", "--result-dir", str(result_dir),
                             str(workload), "64", "1"],
                            capture_output=True, text=True, timeout=120)
    require(result.returncode == 0, result.stdout + result.stderr)
    require("[ERROR]" not in result.stderr, result.stderr)
    require("Results are CORRECT" in result.stdout, result.stdout)


def entries(directory):
    return sorted(p for p in directory.iterdir())


def folders(result_dir, app):
    """<app>.<pid>[.<host>] folders directly under result_dir."""
    pattern = re.escape(app) + r"\.\d+(\..+)?"
    return [p for p in entries(result_dir) if p.is_dir() and re.fullmatch(pattern, p.name)]


def check_host_suffix(tool, workload, root):
    result_dir = root / "single"
    run_workload(tool, workload, result_dir)

    # Each run writes two folders: vtune-lite.<pid>[.<host>] (the launcher:
    # run_config.json) and ze_gemm.<pid>[.<host>] (the workload's own output).
    # Both sit directly in the result directory: there is no host folder level.
    workloads, launchers = folders(result_dir, "ze_gemm"), folders(result_dir, "vtune-lite")
    require(len(workloads) == 1 and len(launchers) == 1,
            f"expected one ze_gemm and one vtune-lite folder in {result_dir}: {entries(result_dir)}")
    require((workloads[0] / "host_timing.txt").stat().st_size > 0,
            f"missing/empty host_timing.txt in {workloads[0]}")

    suffixes = {folder.name.split(".", 2)[2] if folder.name.count(".") >= 2 else ""
                for folder in workloads + launchers}
    require(len(suffixes) == 1, f"processes of one host got different suffixes: {suffixes}")
    suffix = suffixes.pop()
    # Every CI host has a name, so the suffix must be there, and it must be safe.
    require(SAFE.fullmatch(suffix) and suffix not in (".", ".."),
            f"missing or unsafe host suffix {suffix!r}")

    # The exact name is checked for ASCII host names only: for others, the bytes
    # vtune-lite sanitizes (UTF-8 on Linux, the ANSI code page on Windows) cannot be
    # rebuilt reliably from run_config.json or Python's decoded host name.
    config_host = json.loads((launchers[0] / "run_config.json").read_text())["Host"]
    if config_host.isascii():
        require(suffix == sanitize(config_host, ""),
                f"suffix {suffix!r} does not match run_config Host {config_host!r}")
    mine = socket.gethostname()
    if mine.isascii():
        mine = sanitize(mine, "")
        # Windows reports the NetBIOS name, which may differ in case and be truncated.
        if WINDOWS:
            require(mine.lower().startswith(suffix.lower()),
                    f"suffix {suffix!r} is not this host ({mine!r})")
        else:
            require(suffix == mine, f"suffix {suffix!r} is not this host ({mine!r})")


def check_shared_result_dir(tool, workload, root):
    result_dir = root / "shared"
    run_workload(tool, workload, result_dir)
    run_workload(tool, workload, result_dir)

    workloads = folders(result_dir, "ze_gemm")
    require(len(workloads) == 2, f"expected one ze_gemm folder per run: {entries(result_dir)}")
    require(all(p.is_dir() for p in entries(result_dir)),
            f"unexpected files in {result_dir}: {entries(result_dir)}")
    for folder in workloads:
        require((folder / "host_timing.txt").is_file(), f"missing host_timing.txt in {folder}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vtune-lite", type=Path, default=ROOT / "build" / ("vtune-lite" + EXE))
    parser.add_argument("--bin-dir", type=Path, default=ROOT / "build" / "test" / "bin")
    args = parser.parse_args()
    tool = args.vtune_lite.resolve()
    workload = args.bin_dir.resolve() / "ze_gemm" / ("ze_gemm" + EXE)
    require(tool.is_file(), f"missing vtune-lite: {tool}")
    require(workload.is_file(), f"missing workload: {workload}")

    cases = {"host-suffix": check_host_suffix, "shared-result-dir": check_shared_result_dir}
    failures = []
    with tempfile.TemporaryDirectory(prefix="vtl-layout-") as directory:
        for name, check in cases.items():
            try:
                check(tool, workload, Path(directory))
                print(f"[PASSED] result-dir layout: {name}", flush=True)
            except (AssertionError, OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
                failures.append(name)
                print(f"[FAILED] result-dir layout: {name}: {error}", file=sys.stderr, flush=True)
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
