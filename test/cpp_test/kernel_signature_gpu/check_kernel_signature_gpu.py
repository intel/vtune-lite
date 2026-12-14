# ==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

# --no-kernel-signature on a GPU. dpc_gemm (a SYCL kernel whose name has a long
# signature) is profiled with -d -v three times: without the option, with it, and with
# VTUNE_LITE_NoKernelSignature=1 instead of it. The reports are compared:
#
#   - the kernel has a signature without the option (or the test proves nothing);
#   - with it, the kernel is exactly the outermost qualified name of the kernel without the option + "()", then its "[SIMD32 {..} {..}]"
#     shape: no argument list, template argument or lambda is left in the name;
#   - memory copies and every other row that is not a compute kernel are unchanged;
#   - kernel by kernel (tile, shortened name, shape, calls) the compute rows are those
#     expected from the run without the option, so none was renamed or dropped (dpc_gemm has
#     one compute kernel, so the GPU run cannot show two kernels merged: --self-test covers that);
#   - the environment variable gives the same names as the option.
#
# The reference is a run of the same test, not a gold file. Exits with 77 (Skipped)
# when the host has no Intel GPU.
#
# Usage:
#   check_kernel_signature_gpu.py <test-bin-dir> <vtune-lite>
#   check_kernel_signature_gpu.py --self-test     (no GPU: the checks on made-up reports)

import glob
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections import Counter

SKIPPED_RETURN_CODE = 77
ENV_NAME = "VTUNE_LITE_NoKernelSignature"
RUN_TIMEOUT = 120  # seconds per vtune-lite run (a 256x256 GEMM; the CI job has 20 minutes)
APP = "dpc_gemm"
APP_ARGS = ["GPU", "256", "1"]  # small: the result of the GEMM is not what is checked

# A kernel name without its signature: qualified identifiers, then "()", then the shape
# that the verbose report adds to a compute kernel's name.
IDENT = r"[A-Za-z_$][\w$]*"
SCOPE = rf"(?:{IDENT}|\(anonymous namespace\))"
TILE = r"(?:Tile #\d+: )?"
SHAPE = r"\[(?:SIMD(?:_ANY|\d+) )?\{\d+; \d+; \d+\} \{\d+; \d+; \d+\}\]"
SHORT_NAME = re.compile(rf"{TILE}{SCOPE}(?:::{SCOPE})*\(\){SHAPE}")
SHAPE_AT_END = re.compile(SHAPE + r"$")

# A row of the timing table of device_timing.txt:
#   <tile prefix>"name", calls, time, percent, average, min, max
# the name is quoted and may itself contain "," (and, before stripping, anything else).
ROW_RE = re.compile(r'^\s*(' + TILE + r')"(.*)",\s+(\d+),\s+\d+,\s+[\d.]+,\s+\d+,\s+\d+,\s+\d+\s*$')
PROPERTIES_ROW_RE = re.compile(r'^\s*(' + TILE + r')"(.*)",\s+(?:JIT|AOT),')


def parse_device_timing(text):
    """The kernels of a device_timing.txt: (rows, compute names, unparsed). rows is a list of
    (name, calls) of the timing table, compute names the names of the Kernel Properties
    table, which lists compute kernels only, unparsed the table lines that are not a row."""
    rows, compute, unparsed, table = [], [], [], None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Kernel,"):
            table = "properties" if "Compiled" in stripped else "timing"
        elif stripped.startswith("="):
            table = None
        elif table == "timing":
            m = ROW_RE.match(line)
            if m:
                rows.append((m.group(1) + m.group(2), int(m.group(3))))
            elif stripped:
                unparsed.append(stripped)
        elif table == "properties":
            m = PROPERTIES_ROW_RE.match(line)
            if m:
                compute.append(m.group(1) + m.group(2))
            elif stripped:
                unparsed.append(stripped)
    return rows, compute, unparsed


def split_rows(parsed):
    """(compute rows, other rows) of a parse_device_timing() result."""
    rows, compute, _ = parsed
    return ([r for r in rows if r[0] in set(compute)], [r for r in rows if r[0] not in set(compute)])


def expected_short_name(stem):
    """The name utils::StripKernelSignature() gives a demangled kernel name, for the names
    this test sees (qualified names, lambdas, operator() of a lambda): split at the top-level
    "::"; a component is its identifier, or empty for a lambda or an operator; if the last
    component is an identifier (a SYCL kernel type) all identifiers are kept, otherwise only
    the leading ones. None if there is no identifier. Other operators (operator<, conversion
    operators) and "[" in a signature are not modeled."""
    parts, depth, cur, i = [], 0, "", 0
    while i < len(stem):
        c = stem[i]
        if c in "(<{":
            depth += 1
        elif c in ")>}":
            depth -= 1
        if depth == 0 and stem.startswith("::", i):
            parts.append(cur)
            cur, i = "", i + 2
            continue
        cur += c
        i += 1
    parts.append(cur)
    names = []
    for p in parts:
        m = re.match(rf"\s*({SCOPE})", p)
        names.append(m.group(1) if m and not p.lstrip().startswith("operator") else "")
    if not names[-1]:
        n = 0
        while n < len(names) and names[n]:
            n += 1
        names = names[:n]
    names = [n for n in names if n]
    if not any(n != "(anonymous namespace)" for n in names):
        return None
    return "::".join(names) + "()"


def compare_reports(label, base, flagged):
    """The problems of a -d -v report with the kernel signatures hidden (flagged) against
    one without (base), both parse_device_timing() results."""
    base_compute, base_other = split_rows(base)
    flag_compute, flag_other = split_rows(flagged)
    if not base_compute:
        return [f"{label}: no compute kernel in the run without the option"]
    errors = [f"{label}: a table line is not a kernel row: {u!r}" for u in base[2] + flagged[2]]

    expected = Counter()  # (tile prefix + short name + shape, calls) of each baseline kernel
    stems = []
    for name, calls in base_compute:
        m = SHAPE_AT_END.search(name)
        tile = re.match(TILE, name).group(0)
        stem = name[len(tile):m.start()] if m else None
        short = expected_short_name(stem) if m else None
        if short is None:
            errors.append(f"{label}: baseline kernel {name!r} has no shape or no name to keep")
            continue
        stems.append(stem)
        expected[(tile + short + m.group(0), calls)] += 1
    # "(" also is in a name that is already shortened: it has to have one that changes.
    if not any(re.search(r"[(<{]", s) and s != expected_short_name(s) for s in stems):
        errors.append(f"{label}: no kernel has a signature without the option; the test "
                      f"proves nothing ({stems})")

    # Each kernel exactly as expected (name, tile, shape, calls): nothing merged, renamed,
    # dropped or added.
    if expected != Counter(flag_compute):
        errors.append(f"{label}: compute rows differ: expected {sorted(expected)}, "
                      f"got {sorted(Counter(flag_compute))}")
    for name, _ in flag_compute:
        if not SHORT_NAME.fullmatch(name):
            errors.append(f"{label}: compute kernel name {name!r} is not '<name>()' and its shape")
    # Memory copies, barriers, ...: names and calls as without the option.
    if Counter(base_other) != Counter(flag_other):
        errors.append(f"{label}: non-compute rows changed: {sorted(set(base_other) ^ set(flag_other))}")
    if Counter(flagged[1]) != Counter(n for n, _ in flag_compute):
        errors.append(f"{label}: the Kernel Properties table does not list the kernels of the timing table")
    return errors


def compare_all(base, flagged, from_env):
    """The problems of the three runs: the option and the environment variable each against
    the run without, and the two against each other."""
    errors = compare_reports("--no-kernel-signature", base, flagged)
    errors += compare_reports(f"{ENV_NAME}=1", base, from_env)
    if Counter(split_rows(from_env)[0]) != Counter(split_rows(flagged)[0]):
        errors.append(f"{ENV_NAME}=1 shows other kernels than --no-kernel-signature")
    return errors


def run_dpc_gemm(vtune_lite, bin_dir, options, extra_env=None, logs=None):
    """Runs vtune-lite -d -v with options on dpc_gemm and returns the parsed
    device_timing.txt; raises RuntimeError if the run fails. The output of the run is
    appended to logs (a list), also when it fails or times out."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("VTUNE_LITE_")}
    env.update(extra_env or {})
    with tempfile.TemporaryDirectory(prefix="vtl_ksig_") as result_dir:
        os.chmod(result_dir, 0o700)  # not what a restrictive umask made of it
        command = ([vtune_lite, "-d", "-v"] + options + ["--result-dir", result_dir,
                   os.path.join(bin_dir, APP, APP)] + APP_ARGS)
        # own session: on a timeout the whole group goes, also an app that vtune-lite forked
        proc = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, start_new_session=True)
        try:
            out, err = proc.communicate(timeout=RUN_TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            out, err = proc.communicate()
            if logs is not None:
                logs.append(f"$ {' '.join(command)}\n{out}\n{err}")
            raise RuntimeError(f"timeout after {RUN_TIMEOUT}s: {' '.join(command)}")
        if logs is not None:
            logs.append(f"$ {' '.join(command)}\n{out}\n{err}")
        if proc.returncode != 0:
            raise RuntimeError(f"exit status {proc.returncode}: {' '.join(command)}\n{err}\n{out}")
        found = sorted(glob.glob(os.path.join(glob.escape(result_dir), "**", "device_timing.txt"), recursive=True))
        if not found:
            raise RuntimeError(f"no device_timing.txt in the result of: {' '.join(command)}")
        text = ""
        for path in found:  # one per process (e.g. a child process): none is left unchecked
            with open(path, "r", errors="replace") as f:
                text += f.read() + "\n"
        return parse_device_timing(text)


def intel_gpu_possible(vendors):
    """Whether a host with render nodes of these PCI vendors (None: sysfs did not say) can have
    an Intel GPU: one is Intel, or one is unknown (some containers). No node, or only others: no."""
    return any(v is None or v == "0x8086" for v in vendors)


def has_gpu():
    """Whether this host may have an Intel GPU: a /dev/dri render node whose PCI vendor is
    Intel or unreadable. Only readable non-Intel vendors (or no node) skip the test."""
    vendors = []
    for node in glob.glob("/dev/dri/renderD*"):
        try:
            with open(f"/sys/class/drm/{os.path.basename(node)}/device/vendor") as f:
                vendors.append(f.read().strip())
        except OSError:
            vendors.append(None)
    return intel_gpu_possible(vendors)


def main_gpu(bin_dir, vtune_lite):
    if sys.platform != "linux" or not has_gpu():
        print("[SKIPPED] kernel_signature_gpu: needs Linux with an Intel GPU render node (/dev/dri/renderD*)")
        return SKIPPED_RETURN_CODE
    if not os.path.exists(os.path.join(bin_dir, APP, APP)):
        print(f"[ERROR] {APP} not found in {bin_dir}", file=sys.stderr)
        return 1
    logs = []
    try:
        base = run_dpc_gemm(vtune_lite, bin_dir, [], logs=logs)
        flagged = run_dpc_gemm(vtune_lite, bin_dir, ["--no-kernel-signature"], logs=logs)
        from_env = run_dpc_gemm(vtune_lite, bin_dir, [], {ENV_NAME: "1"}, logs)
    except RuntimeError as e:
        print("\n".join(logs), file=sys.stderr)
        print(f"[ERROR] {e}", file=sys.stderr)
        return 1
    errors = compare_all(base, flagged, from_env)
    if errors:
        print("\n".join(logs), file=sys.stderr)
    for e in errors:
        print(f"[ERROR] {e}", file=sys.stderr)
    if errors:
        return 1
    print("[PASSED] kernel_signature_gpu")
    return 0


# ---- self test: the checks above on made-up reports (no GPU) ----

DPC_FULL = ('RunAndCheck(sycl::_V1::queue, std::vector<float, std::allocator<float> > const&, '
            'unsigned int, float)::{lambda(sycl::_V1::handler&)#1}::operator()(sycl::_V1::handler&) const::__GEMM')
DPC_SHORT = "RunAndCheck::__GEMM()"
SHAPE_TEXT = "[SIMD32 {64; 1024; 1} {16; 1; 1}]"
MEMORY = [("zeCommandListAppendMemoryCopy(M2D)[1048576]", 12), ("zeCommandListAppendMemoryCopy(D2M)[262144]", 4)]


def make_report(kernels, others=MEMORY):
    """A made-up device_timing.txt, parsed: kernels and others are lists of (name, calls)."""
    text = "== L0 Backend ==\n\n  Kernel, Calls, Time (ns), Time (%), Average (ns), Min (ns), Max (ns)\n"
    for name, calls in kernels + others:
        text += f'"{name}", {calls:>8}, {calls * 1000:>12}, 12.500000, 1000, 900, 1100\n'
    text += "\n\n=== Kernel Properties ===\n\n  Kernel, Compiled, SIMD, Number of Arguments\n"
    for name, _ in kernels:
        text += f'"{name}",      JIT,   32,                   4\n'
    return parse_device_timing(text)


def self_test():
    failures = []

    def expect(label, errors, ok):
        if bool(errors) == ok:
            failures.append(f"{label}: expected {'no errors' if ok else 'errors'}, got {errors}")

    base = make_report([(DPC_FULL + SHAPE_TEXT, 4)])

    def check(label, ok, kernels, others=MEMORY, base=base):
        expect(label, compare_reports("t", base, make_report(kernels, others)), ok)

    check("good", True, [(DPC_SHORT + SHAPE_TEXT, 4)])
    check("tile prefix", True, [("Tile #0: " + DPC_SHORT + SHAPE_TEXT, 4)],
          base=make_report([("Tile #0: " + DPC_FULL + SHAPE_TEXT, 4)]))
    check("not shortened", False, [(DPC_FULL + SHAPE_TEXT, 4)])
    for bad in ("RunAndCheck::__GEMM<float>()", "RunAndCheck::__GEMM(int)", "RunAndCheck::{lambda#1}()", "Other::Name()",
                "RunAndCheck::WrongScope::__GEMM()", "RunAndCheck()", "__GEMM()", "()"):
        check(bad, False, [(bad + SHAPE_TEXT, 4)])
    check("no shape", False, [(DPC_SHORT, 4)])
    check("shape changed", False, [(DPC_SHORT + "[SIMD16 {64; 1024; 1} {16; 1; 1}]", 4)])
    check("calls changed", False, [(DPC_SHORT + SHAPE_TEXT, 3)])
    check("kernel lost", False, [])
    check("memory copy renamed", False, [(DPC_SHORT + SHAPE_TEXT, 4)],
          [("zeCommandListAppendMemoryCopy()", 12), MEMORY[1]])
    check("memory copy lost", False, [(DPC_SHORT + SHAPE_TEXT, 4)], MEMORY[:1])
    # Copilot: two baseline kernels, the first twice, the second gone
    gemms = make_report([(DPC_FULL + SHAPE_TEXT, 2), (DPC_FULL + "2" + SHAPE_TEXT, 2)])
    check("kernel duplicated, other missing", False,
          [(DPC_SHORT + SHAPE_TEXT, 2), (DPC_SHORT + SHAPE_TEXT, 2)], base=gemms)
    check("two kernels", True, [(DPC_SHORT + SHAPE_TEXT, 2), (DPC_SHORT.replace("__GEMM", "__GEMM2") + SHAPE_TEXT, 2)], base=gemms)
    # Copilot: two template instantiations of one kernel shorten to the same name: two separate
    # rows with that name pass, one merged row (summed calls) fails
    inst = make_report([("ns::Kern<int>::run(sycl::_V1::queue&)" + SHAPE_TEXT, 2),
                        ("ns::Kern<float>::run(sycl::_V1::queue&)" + SHAPE_TEXT, 2)])
    inst_short = "ns::Kern::run()" + SHAPE_TEXT
    check("same short name, two rows", True, [(inst_short, 2), (inst_short, 2)], base=inst)
    check("same short name, merged row", False, [(inst_short, 4)], base=inst)
    check("same short name, one row lost", False, [(inst_short, 2)], base=inst)
    inst_shapes = make_report([("ns::Kern<int>::run(sycl::_V1::queue&)" + SHAPE_TEXT, 2),
                               ("ns::Kern<float>::run(sycl::_V1::queue&)[SIMD16 {8; 1; 1} {8; 1; 1}]", 3)])
    check("same short name, different shapes", True,
          [(inst_short, 2), ("ns::Kern::run()[SIMD16 {8; 1; 1} {8; 1; 1}]", 3)], base=inst_shapes)
    check("tile prefix dropped", False, [(DPC_SHORT + SHAPE_TEXT, 4)], base=make_report([("Tile #0: " + DPC_FULL + SHAPE_TEXT, 4)]))
    check("extra kernel", False, [(DPC_SHORT + SHAPE_TEXT, 4), (DPC_SHORT + SHAPE_TEXT, 4)])
    two = make_report([(DPC_FULL + SHAPE_TEXT, 2), (DPC_FULL + "2" + SHAPE_TEXT, 2)])
    check("kernels merged", False, [(DPC_SHORT + SHAPE_TEXT, 4)], base=two)
    # a kernel with no signature in the run without the option: nothing to test
    check("no signature to drop", False, [("GEMM()" + SHAPE_TEXT, 4)], base=make_report([("GEMM" + SHAPE_TEXT, 4)]))
    # Copilot: "(" in an already shortened name is no signature; the same in both reports passed
    check("baseline already shortened", False, [(DPC_SHORT + SHAPE_TEXT, 4)], base=make_report([(DPC_SHORT + SHAPE_TEXT, 4)]))
    # the three runs: the environment variable has to match the option, and not be ignored
    good, full = make_report([(DPC_SHORT + SHAPE_TEXT, 4)]), base
    expect("three runs ok", compare_all(base, good, good), True)
    expect("env var ignored", compare_all(base, good, full), False)
    other = make_report([(DPC_SHORT.replace("__GEMM", "__OTHER") + SHAPE_TEXT, 4)])
    expect("env var differs from the option", compare_all(base, good, other), False)
    # a report whose lines do not parse
    bad = parse_device_timing("  Kernel, Calls, Time (ns), Time (%), Average (ns), Min (ns), Max (ns)\n"
                              '"x", 1, oops\n')
    expect("unparsed row", compare_reports("t", base, (good[0], good[1], bad[2])), False)
    expect("no kernel at all", compare_reports("t", make_report([]), make_report([])), False)

    # which hosts are skipped: no node, or only readable non-Intel vendors
    for vendors, ok in (([], False), (["0x1002"], False), (["0x8086"], True), ([None], True),
                        ([None, "0x1002"], True), (["0x1002", "0x8086"], True)):
        if intel_gpu_possible(vendors) != ok:
            failures.append(f"intel_gpu_possible({vendors}) should be {ok}")

    for f in failures:
        print(f"[ERROR] {f}", file=sys.stderr)
    if failures:
        return 1
    print("[PASSED] kernel_signature_gpu self-test")
    return 0


def main():
    if sys.argv[1:] == ["--self-test"]:
        return self_test()
    if len(sys.argv) != 3:
        print(f"[ERROR] usage: {sys.argv[0]} <test-bin-dir> <vtune-lite> | --self-test", file=sys.stderr)
        return 1
    return main_gpu(sys.argv[1], sys.argv[2])


if __name__ == "__main__":
    sys.exit(main())
