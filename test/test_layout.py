#==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

# Where the test harness finds test binaries and writes its output.
#
# The workloads are built incrementally in the source tree
# (test/cpp_test/build) and installed into the vtune-lite build directory, so a
# clean vtune-lite build does not force a rebuild of the tests:
#
#   <vtune-lite build>/test/bin/<workload>/       one directory per workload: its
#                                               binary and data files (.spv kernels)
#   <vtune-lite build>/test/output/<group>/logs/     per-scenario logs
#   <vtune-lite build>/test/output/<group>/results/<test>/  vtune-lite output files,
#                                               one directory per tests.txt test
#
#   <vtune-lite build>/test/fuzz_build/           the clang build of vtune-lite with
#                                               the fuzz targets (the [fuzz_*] tests)
#
# <group> is cpp_test or python_test. test_vtune_lite.py --output-dir replaces
# <vtune-lite build>/test/output with a directory of the caller's choice, e.g. a
# short one on Windows where vtune-lite output paths must stay under MAX_PATH.

import os
import platform

_HERE = os.path.dirname(os.path.abspath(__file__))
_VTUNE_LITE_SRC_DIR = os.path.normpath(os.path.join(_HERE, ".."))
# Last-resort build directory when none is detected (the historic default).
DEFAULT_VTUNE_LITE_BUILD_DIR = os.path.join(_VTUNE_LITE_SRC_DIR, "build")
# Set by test_vtune_lite.py so child scripts use the same build directory.
BUILD_DIR_ENV = "VTUNE_LITE_BUILD_DIR"


def exe(name):
    """Executable file name for the current platform."""
    return name + ".exe" if platform.system() == "Windows" else name


def vtune_lite_exe_in(build_dir):
    """vtune-lite in build_dir (standalone layout) or build_dir/bin (top-level
    layout); None when neither exists."""
    for path in (os.path.join(build_dir, exe("vtune-lite")),
                 os.path.join(build_dir, "bin", exe("vtune-lite"))):
        if os.path.isfile(path):
            return path
    return None


class BuildDirError(SystemExit):
    """The vtune-lite build directory cannot be detected unambiguously. A SystemExit,
    so a script that does not catch it exits with the message instead of a traceback."""


_detected_build_dir = None


def _is_build_dir(d):
    return bool(vtune_lite_exe_in(d)) and os.path.isfile(os.path.join(d, "CMakeCache.txt"))


def _inside_repo(d):
    """True when d is the repository root or below it. Symlinks are resolved so a
    link cannot make an outside directory look inside."""
    root = os.path.realpath(_VTUNE_LITE_SRC_DIR)
    try:
        return os.path.commonpath([os.path.realpath(d), root]) == root
    except ValueError:  # different drives on Windows
        return False


def find_vtune_lite_build_dir():
    """Detect the vtune-lite build directory, first match wins: $VTUNE_LITE_BUILD_DIR,
    the cwd, its nearest ancestor inside the repository holding a vtune-lite build,
    the only built <repo root>/<dir>, else <repo root>/build.

    The harness executes the vtune-lite it finds, so the search never leaves the
    directories the user chose (the cwd) or controls (the repository): an ancestor
    such as /tmp may be writable by others (CWE-427). Raises BuildDirError when
    several <repo root>/<dir> builds exist, rather than guessing which one to test."""
    global _detected_build_dir
    if _detected_build_dir:
        return _detected_build_dir
    found = os.environ.get(BUILD_DIR_ENV)
    if not found:
        d = os.getcwd()
        while True:
            if _is_build_dir(d):
                found = d
                break
            parent = os.path.dirname(d)
            if parent == d or not _inside_repo(parent):
                break
            d = parent
    if not found:
        candidates = sorted(
            d for d in (os.path.join(_VTUNE_LITE_SRC_DIR, e) for e in os.listdir(_VTUNE_LITE_SRC_DIR))
            if os.path.isdir(d) and _is_build_dir(d))
        if len(candidates) > 1:
            listing = "".join(f"\n[ERROR]   {d}" for d in candidates)
            raise BuildDirError(
                f"[ERROR] Several vtune-lite builds found:{listing}\n"
                f"[ERROR] Pass --vtune-lite-build-dir <build directory> or set ${BUILD_DIR_ENV}.")
        if candidates:
            found = candidates[0]
    _detected_build_dir = os.path.abspath(found) if found else DEFAULT_VTUNE_LITE_BUILD_DIR
    return _detected_build_dir


def vtune_lite_build_dir(build_dir=None):
    return os.path.abspath(build_dir) if build_dir else find_vtune_lite_build_dir()


def default_build_dir_error(build_dir=None):
    """Error message when no build directory was given and the detected one
    holds no vtune-lite. Installing there would create a stray build/ that
    contains only test/; None when the build directory is usable."""
    resolved = vtune_lite_build_dir(build_dir)
    if build_dir or vtune_lite_exe_in(resolved):
        return None
    return (f"[ERROR] No vtune-lite found in the build directory {resolved}. "
            f"Searched ${BUILD_DIR_ENV}, the current directory and its parents inside "
            f"{_VTUNE_LITE_SRC_DIR}, and "
            f"{_VTUNE_LITE_SRC_DIR}/*. Pass --vtune-lite-build-dir <build directory> "
            f"(and --vtune-lite-exe if needed), or build the repository root first.")


def test_root(build_dir=None):
    """Install prefix of the test workloads."""
    return os.path.join(vtune_lite_build_dir(build_dir), "test")


def fuzz_build_dir(build_dir=None):
    """The clang build of vtune-lite with the fuzz targets: <vtune-lite build>/test/fuzz_build.

    build_dir: the vtune-lite build directory (None: the default one).
    """
    return os.path.join(test_root(build_dir), "fuzz_build")


def fuzz_bin_dir(build_dir=None):
    """The directory of the C++ fuzz_* binaries of the fuzz build, {fuzz_bin} in
    tests.txt.

    build_dir: the vtune-lite build directory (None: the default one).
    """
    return os.path.join(fuzz_build_dir(build_dir), "test", "fuzz", "cpp")


def bin_dir(build_dir=None):
    return os.path.join(test_root(build_dir), "bin")


def workload_exe(test_bin_dir, name):
    """Installed executable of workload <name>. Each workload installs into its
    own bin/<name>/ so data files with the same name (e.g. two tests shipping a
    gemm.spv) cannot overwrite each other."""
    return os.path.join(test_bin_dir, name, exe(name))


def remove_flat_bin_files(build_dir=None):
    """Delete files left directly in bin/ by the old flat layout. bin/<name>
    used to be a binary and is now a directory, so a stale file there makes
    cmake --install fail; the new layout keeps only directories in bin/."""
    root = bin_dir(build_dir)
    if not os.path.isdir(root):
        return
    for entry in os.listdir(root):
        path = os.path.join(root, entry)
        if os.path.isfile(path) or os.path.islink(path):
            os.remove(path)


def output_dir(build_dir=None, group="cpp_test", root=None):
    """Output directory of a test group, under root when given."""
    base = os.path.abspath(root) if root else os.path.join(test_root(build_dir), "output")
    return os.path.join(base, group)


# Windows paths longer than this fail in vtune-lite, which is not long-path aware
# (MAX_PATH is 260 including the terminating NUL; directories get 248).
WINDOWS_MAX_PATH = 259


def windows_path_too_long(path):
    """True when path cannot be created on Windows without long-path support."""
    return platform.system() == "Windows" and len(path) > WINDOWS_MAX_PATH


def logs_dir(group_output_dir):
    return os.path.join(group_output_dir, "logs")


def results_dir(group_output_dir, test=None):
    """Results root, or the results directory of one tests.txt test."""
    root = os.path.join(group_output_dir, "results")
    return os.path.join(root, test) if test else root


def metric_scratch_dir(group_output_dir, test=None):
    """Where metric scenarios write before run_test.py moves the files to results."""
    root = os.path.join(group_output_dir, "metric_scratch")
    return os.path.join(root, test) if test else root
