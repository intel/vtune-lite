#!/usr/bin/python3
#==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================
"""Check the installed command-line tools of a vtune-lite install tree.

The Python tools install as a private package under <prefix>/share/vtune-lite/python
with the commands vtune-lite-view, vtune-lite-mergetrace and vtune-lite-perfmetrics in
<prefix>/bin (the other modules are run with python3 -m). This test checks what
a distribution package needs of them: each entry point exists, is executable, starts
with `#!/usr/bin/python3`, carries no language suffix, answers --help with status 0,
and bin/ holds nothing but executables. The package modules and the metric configuration
directory must be present as well.

Usage: installed_layout_test.py [--install-dir <prefix> | --vtune-lite <exe>]

Without an install tree the test reports itself skipped (exit 77), as the other
installed_* tests do, so a build-tree run of the suite is not failed by it.
"""
import argparse
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

SKIPPED_RETURN_CODE = 77
ENTRY_POINTS = ("vtune-lite-view", "vtune-lite-mergetrace", "vtune-lite-perfmetrics")
NOT_COMMANDS = ("vtune-lite-addrasm", "vtune-lite-summary", "vtune-lite-categorize")
PACKAGE_DIR = Path("share") / "vtune-lite" / "python" / "vtune_lite_tools"
PACKAGE_FILES = ("__init__.py", "view.py", "mergetrace.py", "perfmetrics.py",
                 "addrasm.py", "perfdashboard.py", "summary/__init__.py", "summary/summary.py",
                 "summary/categorize.py", "summary/schemas/LLaMA.json")
METRICS_CONFIG_DIRS = ("etc/vtune-lite/metrics/config",)
# The #! of the installed commands: an absolute interpreter path, /usr/bin/python3
# unless the build set VTUNE_LITE_PYTHON (a distribution whose python3 is too old
# names the newer one it ships); never `env`.
DEFAULT_SHEBANG = "#!/usr/bin/python3"
SHEBANG_PATTERN = re.compile(r"^#!(/[^\s]*python3(\.\d+)?)$")


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def is_installed(prefix):
    return (prefix / "bin" / "vtune-lite").is_file() and (prefix / PACKAGE_DIR).is_dir()


def find_install_dir(install_dir, vtune_lite):
    if install_dir:
        # resolved: Python reports absolute cache paths, which the byte-code check compares
        return Path(install_dir).resolve(), "--install-dir", True
    candidates = []
    if vtune_lite:
        prefix = Path(vtune_lite).resolve().parent.parent
        candidates.append((prefix, "--vtune-lite"))
        # The Fusion asset's staged package tree (a /usr layout, so its prefix is usr/).
        candidates.append((prefix / "packages" / "vtune-lite" / "usr", "the asset's package directory"))
    if os.environ.get("VTUNE_LITE_ROOT"):
        candidates.append((Path(os.environ["VTUNE_LITE_ROOT"]), "$VTUNE_LITE_ROOT"))
    tool = shutil.which("vtune-lite")
    if tool:
        candidates.append((Path(tool).resolve().parent.parent, "vtune-lite in PATH"))
    for prefix, source in candidates:
        if is_installed(prefix):
            return prefix, source, False
    return (candidates[0] + (False,)) if candidates else (Path("/nonexistent"), "nothing", False)


def check_entry_point(path):
    require(path.is_file(), f"{path} is missing")
    require(path.suffix == "", f"{path.name}: an installed command must not carry a language suffix")
    mode = path.stat().st_mode
    require(mode & stat.S_IXUSR and mode & stat.S_IXGRP and mode & stat.S_IXOTH, f"{path} is not executable (mode {oct(mode)})")
    with path.open("rb") as f:
        first = f.readline().decode("utf-8", "replace").rstrip("\n")
    require(SHEBANG_PATTERN.match(first),
            f"{path}: shebang is {first!r}, expected an absolute python3 interpreter such as {DEFAULT_SHEBANG!r}")
    out = subprocess.run([str(path), "--help"], capture_output=True, text=True, timeout=120,
                         env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    require(out.returncode == 0, f"{path} --help failed ({out.returncode}): {out.stderr.strip()[:300]}")
    require(path.name in (out.stdout + out.stderr), f"{path} --help does not mention {path.name}")
    return first


def check_bin_dir(prefix):
    """vtune-lite's own entries of bin/ (the prefix may be a shared one such as
    /usr, where other packages' files are none of this test's business)."""
    bin_dir = prefix / "bin"
    ours = [e for e in bin_dir.iterdir() if e.name == "vtune-lite" or e.name.startswith("vtune-lite-")
            or e.name.startswith("vtune_lite")]
    require(ours, f"{bin_dir}: no vtune-lite entries")
    for entry in ours:
        require(entry.is_file(), f"{entry}: only files belong in bin/ (found a directory or a dangling link)")
        require(entry.stat().st_mode & stat.S_IXUSR, f"{entry}: non-executable file in bin/")
        require(not entry.name.endswith(".py"), f"{entry}: Python script with a .py suffix in bin/")


def check_package(prefix):
    for rel in PACKAGE_FILES:
        require((prefix / PACKAGE_DIR / rel).is_file(), f"{prefix / PACKAGE_DIR / rel} is missing")
    out = subprocess.run([sys.executable, "-B", "-c",
                          "import sys; sys.path.insert(0, sys.argv[1]); "
                          "import vtune_lite_tools.view, vtune_lite_tools.mergetrace, vtune_lite_tools.addrasm,"
                          "vtune_lite_tools.summary.summary, vtune_lite_tools.summary.categorize; print('ok')",
                          str(prefix / PACKAGE_DIR.parent)], capture_output=True, text=True, timeout=120)
    require(out.returncode == 0 and out.stdout.strip() == "ok",
            f"the installed vtune_lite_tools package does not import: {out.stderr.strip()[:300]}")


def entry_point_python(prefix):
    """The interpreter the entry points run with: the one their #! names when it
    exists on this host, else the one running this test."""
    with (prefix / "bin" / ENTRY_POINTS[0]).open("rb") as f:
        shebang = f.readline().decode("utf-8", "replace").rstrip("\n")[len("#!"):]
    return shebang if os.access(shebang, os.X_OK) else sys.executable


def check_byte_compiled(prefix):
    """The package is byte-compiled at install time (as Fedora's %py_byte_compile
    does for a private module directory) for the interpreter the entry points run
    with: every module has a .pyc for it, and that interpreter accepts it (magic
    and recorded source mtime match, so it is loaded rather than recompiled)."""
    pkg = prefix / PACKAGE_DIR
    python = entry_point_python(prefix)
    tag = subprocess.run([python, "-c", "import sys; print(sys.implementation.cache_tag)"],
                         capture_output=True, text=True, timeout=60, check=True).stdout.strip()
    missing = [str(py.relative_to(pkg)) for py in pkg.rglob("*.py")
               if not (py.parent / "__pycache__" / f"{py.stem}.{tag}.pyc").is_file()]
    if missing and not any(pkg.rglob("*.pyc")):
        print(f"[INFO] {pkg} is not byte-compiled (VTUNE_LITE_BYTE_COMPILE=OFF)")
        return False
    require(not missing, f"{pkg}: no {tag} byte-code for {', '.join(missing)} ({python})")
    # -v logs "<pyc> matches <py>" for byte-code it accepts, and "bytecode is stale"
    # for byte-code it recompiles from source instead.
    out = subprocess.run([python, "-B", "-v", "-c",
                          "import sys; sys.path.insert(0, sys.argv[1]); import vtune_lite_tools.view",
                          str(prefix / PACKAGE_DIR.parent)], capture_output=True, text=True, timeout=60)
    require(out.returncode == 0, f"importing the installed package with {python} failed: {out.stderr.strip()[-300:]}")
    pyc = pkg / "__pycache__" / f"view.{tag}.pyc"
    require(re.search(rf"^# {re.escape(str(pyc))} matches ", out.stderr, re.MULTILINE),
            f"{python} does not use {pyc}: " + "; ".join(
                line for line in out.stderr.splitlines() if "view" in line and "vtune_lite_tools" in line)[:400])
    return True


def check_metrics_config(prefix):
    # <prefix>/etc for a self-contained tree; <prefix>/../etc for a /usr-style tree
    # whose configuration is beside it (a distribution package: /usr and /etc).
    candidates = [prefix / d for d in METRICS_CONFIG_DIRS]
    candidates.append(prefix.resolve().parent / "etc" / "vtune-lite" / "metrics" / "config")
    found = [c for c in candidates if c.is_dir() and any(c.rglob("*.txt"))]
    require(found, f"no metric configuration directory under {', '.join(str(c) for c in candidates)}")
    return found[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--install-dir", type=Path, help="install prefix of vtune-lite")
    where.add_argument("--vtune-lite", type=Path, metavar="EXE",
                       help="the vtune-lite under test; its install prefix is the parent of its bin directory")
    args = parser.parse_args()

    prefix, source, named = find_install_dir(args.install_dir, args.vtune_lite)
    print(f"[INFO] install prefix: {prefix} (from {source})")
    if not (named or is_installed(prefix)):
        print(f"SKIPPED: no vtune-lite install tree with the Python tools under {prefix}; "
              "pass --install-dir <prefix> to check an install tree")
        return SKIPPED_RETURN_CODE

    check_bin_dir(prefix)
    for name in NOT_COMMANDS:
        require(not (prefix / "bin" / name).exists(), f"{prefix / 'bin' / name}: module-only tool installed as a command")
    shebangs = {check_entry_point(prefix / "bin" / name) for name in ENTRY_POINTS}
    require(len(shebangs) == 1, f"the entry points name different interpreters: {', '.join(sorted(shebangs))}")
    check_package(prefix)
    compiled = check_byte_compiled(prefix)
    config = check_metrics_config(prefix)
    print(f"PASS: {len(ENTRY_POINTS)} entry points in {prefix / 'bin'}, package {prefix / PACKAGE_DIR}"
          f"{' (byte-compiled)' if compiled else ''}, metric configs in {config}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as error:
        print(f"FAIL: {error}", file=sys.stderr)
        sys.exit(1)
