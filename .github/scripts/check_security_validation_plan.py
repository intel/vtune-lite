#!/usr/bin/env python3
# ==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

"""Consistency check for doc/security_validation_plan.md.

1. Plan integrity: every automated test (Aut = A) in the test case table must
   name something that exists -- a [section] of test/tests.txt, a directory under
   test/cpp_test, or a step name of .github/workflows/build_and_test.yml -- and
   every SV id referenced anywhere in the plan must be a row of the table.
2. Pull request traceability (when --changed-files and --pr-body are given): a
   change to a security-relevant path that does not update the plan must state
   which tests cover it, with a line in the PR description:
       Security validation: SV-07, SV-14
   or  Security validation: none - <why no security test is affected>
   A pull request that changes the plan itself is exempt from that line by
   design: updating the plan is the traceability.

Exit status is the number of problems found.
"""

import argparse
import fnmatch
import os
import re
import sys

PLAN = "doc/security_validation_plan.md"
TESTS_TXT = "test/tests.txt"
CPP_TEST_DIR = "test/cpp_test"
CI_WORKFLOW = ".github/workflows/build_and_test.yml"

# Paths whose change must be traced to the plan.
SECURITY_RELEVANT = [
    "src/**",
    "scripts/*.py",
    "scripts/**/*.py",
    "skills/**",
    "test/security/*",
    "test/security_runtime_test.py",
    "test/test_dashboard_bridge.py",
    "test/cpp_test/security/*",
    ".github/scripts/*",
    "cmake/Hardening.cmake",
    "cmake/ThirdPartyVersions.cmake",
    ".github/workflows/dependency_submission.yml",
    "bandit.yaml",
    "doc/secure_deployment.md",
    "doc/input_validation_and_error_handling.md",
    "doc/vulnerability_handling.md",
    CI_WORKFLOW,
]

SV_ID = re.compile(r"\bSV-\d{2}\b")
# "Security validation: SV-07, SV-14" (free text may follow after a dash or
# parenthesis) or "Security validation: none - <reason>" (hyphen or dash).
TRACE_LINE = re.compile(
    r"^\s*Security validation:\s*(?:(?P<ids>SV-\d{2}(?:\s*,\s*SV-\d{2})*)(?:\s*[-\u2013\u2014(].*)?"
    r"|none\s*[-\u2013\u2014]\s*(?P<why>\S.*))\s*$",
    re.IGNORECASE | re.MULTILINE)


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def table_rows(text, first_header):
    """Rows of the markdown table whose header starts with first_header."""
    rows, in_table = [], False
    for line in text.splitlines():
        if line.startswith("| " + first_header):
            in_table = True
            continue
        if in_table:
            if not line.startswith("|"):
                break
            if re.match(r"^\|[-\s|]+\|$", line):
                continue
            rows.append([c.strip() for c in line.strip("|").split("|")])
    return rows


def workflow_steps(root):
    """Step names of every workflow under .github/workflows (cited as `CI step ...`)."""
    names = set()
    wdir = os.path.join(root, ".github", "workflows")
    for f in os.listdir(wdir):
        if f.endswith((".yml", ".yaml")):
            names |= set(re.findall(r"^\s*-\s*name:\s*(.+?)\s*$", read(os.path.join(wdir, f)), re.MULTILINE))
    return names


def known_targets(root):
    sections = set(re.findall(r"^\[([^\]]+)\]", read(os.path.join(root, TESTS_TXT)), re.MULTILINE))
    dirs = {d for d in os.listdir(os.path.join(root, CPP_TEST_DIR))
            if os.path.isdir(os.path.join(root, CPP_TEST_DIR, d))}
    steps = set(re.findall(r"^\s*-\s*name:\s*(.+?)\s*$", read(os.path.join(root, CI_WORKFLOW)), re.MULTILINE))
    return sections, dirs, steps


def check_plan(root):
    problems = []
    plan = read(os.path.join(root, PLAN))
    rows = table_rows(plan, "ID ")
    ids = {}
    for r in rows:
        if len(r) < 6:
            problems.append(f"{PLAN}: malformed test row: {' | '.join(r)}")
            continue
        if r[0] in ids:
            problems.append(f"{PLAN}: duplicate test id {r[0]}")
        ids[r[0]] = r
    if not ids:
        problems.append(f"{PLAN}: no test case table found")
        return problems

    referenced = set(SV_ID.findall(plan))
    for sv in sorted(referenced - set(ids)):
        problems.append(f"{PLAN}: {sv} is referenced but has no row in the test case table")

    sections, dirs, steps = known_targets(root)
    for sv, r in sorted(ids.items()):
        aut, where = r[2], r[5]
        if aut != "A":
            continue
        names = re.findall(r"`([^`]+)`", where)
        # An automated row must name at least one thing CI runs; it may also
        # cite per-release scripts, which must exist in the tree.
        ci_names = 0
        for n in names:
            short = n.split("/")[-1]
            if n in sections or short in sections or short in dirs or n in steps or \
                    (n.startswith("cpp_test/") and n.split("/")[1] in dirs):
                ci_names += 1
                continue
            if os.path.isfile(os.path.join(root, n)) or os.path.isfile(os.path.join(root, "test/security", short)) \
                    or os.path.isfile(os.path.join(root, ".github/workflows", short)) or n in workflow_steps(root):
                continue
            problems.append(f"{PLAN}: {sv} refers to `{n}`, which is not a tests.txt section, "
                            f"a {CPP_TEST_DIR} directory, a {CI_WORKFLOW} step or a file in the tree")
        if ci_names == 0:
            problems.append(f"{PLAN}: {sv} is automated (A) but names no tests.txt section, "
                            f"{CPP_TEST_DIR} directory or CI step")
    # Objective table: every listed test id must exist (ranges like SV-01..SV-06 are expanded).
    for r in table_rows(plan, "Objective "):
        if len(r) < 4:
            continue
        for a, b in re.findall(r"SV-(\d{2})\.\.SV-(\d{2})", r[3]):
            for i in range(int(a), int(b) + 1):
                if f"SV-{i:02d}" not in ids:
                    problems.append(f"{PLAN}: objective row {r[0]} covers SV-{i:02d}, which does not exist")
    return problems


def check_pr(root, changed, body):
    plan_changed = PLAN in changed
    relevant = [f for f in changed
                if any(fnmatch.fnmatch(f, pat) for pat in SECURITY_RELEVANT)]
    if not relevant or plan_changed:
        return []
    m = TRACE_LINE.search(body or "")
    if not m:
        return [f"security-relevant files changed ({', '.join(relevant[:5])}"
                f"{', ...' if len(relevant) > 5 else ''}) without updating {PLAN}: "
                "add a line 'Security validation: SV-nn[, SV-nn]' naming the tests that cover "
                "the change, or 'Security validation: none - <reason>' to the PR description"]
    problems = []
    if m.group("ids"):
        plan_ids = {r[0] for r in table_rows(read(os.path.join(root, PLAN)), "ID ")}
        for sv in re.findall(r"SV-\d{2}", m.group("ids").upper()):
            if sv not in plan_ids:
                problems.append(f"PR description names {sv}, which is not in {PLAN}")
    return problems


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", default=".")
    p.add_argument("--changed-files", help="file with one changed path per line (PR mode)")
    p.add_argument("--pr-body", help="file with the pull request description (PR mode)")
    a = p.parse_args()

    problems = check_plan(a.root)
    if a.changed_files:
        changed = [l.strip() for l in read(a.changed_files).splitlines() if l.strip()]
        body = read(a.pr_body) if a.pr_body and os.path.exists(a.pr_body) else ""
        problems += check_pr(a.root, changed, body)

    for x in problems:
        print(f"::error::{x}")
    if not problems:
        print("security validation plan: OK")
    return len(problems)


if __name__ == "__main__":
    sys.exit(main())
