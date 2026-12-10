# =============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

# Checks the chrome trace of a ze_mutable_cmdlist run. One command is appended to a mutable
# command list and executed four times, with an update before each run after the first
# (the sample then runs four more times on a second list, listed after these):
#   1. add_one      group count 32, group size 1
#   2. add_one      group count 64, group size 1   (group count updated)
#   3. multiply_two group count 64, group size 1   (kernel switched)
#   4. multiply_two group count 32, group size 2   (group count and group size updated)
# A second list, whose command has a mutable signal event (application event A, then B, then
# none, then a rejected update), runs four more times, one record each:
#   5. add_one      group count 16
#   6. add_one      group count 8    (signal event updated to B)
#   7. add_one      group count 4    (signal event removed)
#   8. add_one      group count 2    (after a rejected update)
# A shadow command list that does not follow the updates reports the first launch three times.
# Usage (from run_test.py -e): check_mutations.py <output files>
# (a run where the sample exits 77, no mutable command list support, is skipped by
# run_test.py before this script is called)

import argparse
import json
import os
import re
import sys

EXPECTED = [("add_one", 32, 1), ("add_one", 64, 1), ("multiply_two", 64, 1),
            ("multiply_two", 32, 2), ("add_one", 16, 1), ("add_one", 8, 1), ("add_one", 4, 1),
            ("add_one", 2, 1)]
KERNELS = ("add_one", "multiply_two")

# Chrome names carry the shapes: "add_one[SIMD32 {64; 1; 1} {1; 1; 1}]", group count, then
# group size.
NAME = re.compile(r"^([^\[]+)\[(?:SIMD\w+ )?\{(\d+); *\d+; *\d+\} *\{(\d+); *\d+; *\d+\}")


def launches(filename):
  with open(filename, 'r') as fp:
    data = json.loads(fp.read(), strict=False)
  events = data.get("traceEvents", data) if isinstance(data, dict) else data
  ops = sorted((e for e in events if e.get("ph") == "X" and e.get("cat") == "gpu_op"),
               key=lambda e: float(e["ts"]))
  result = []
  for e in ops:
    match = NAME.match(e["name"])
    if match and match.group(1) in KERNELS:
      result.append((match.group(1), int(match.group(2)), int(match.group(3))))
  return result


def resolve_trace(filename):
  # run_test.py renames chrome traces (output_chrome_<scenario>_<name>.json)
  # before running the checker, but passes the original paths.
  if os.path.exists(filename):
    return filename
  folder, name = os.path.split(filename)
  if os.path.isdir(folder):
    for candidate in sorted(os.listdir(folder)):
      if candidate.endswith("_" + name):
        return os.path.join(folder, candidate)
  return None


def main():
  parser = argparse.ArgumentParser(description="Check the launches of ze_mutable_cmdlist.")
  parser.add_argument('output_files', nargs='*', help='output files')
  parser.add_argument('--cmd', type=str, nargs=argparse.REMAINDER, help='workload command line')
  args = parser.parse_args()

  checked = 0
  for filename in args.output_files:
    if not filename.endswith(".json"):
      continue
    trace = resolve_trace(filename)
    if trace is None:
      continue
    checked += 1
    found = launches(trace)
    if found != EXPECTED:
      print(f"[ERROR] {trace}: kernel launches (name, group count, group size) {found}, expected {EXPECTED}")
      return 1
  if checked == 0:
    print(f"[ERROR] No chrome trace found in the output files: {args.output_files}")
    return 1
  print(f"[INFO] {checked} trace(s) checked: the launches follow the command list mutations")
  return 0


if __name__ == "__main__":
  sys.exit(main())
