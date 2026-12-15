#==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

# Validates host <-> device timestamp synchronization in vtune-lite chrome traces
# produced for the timestamp_sync and ze_timestamp_sync tests.
#
# For every iteration the application signals a common event from the host
# (zeEventHostSignal) which releases TimestampSyncKernel on all devices, so:
#   - with host API calls in the trace (--chrome-call-logging) the kernel start
#     on every device must be within [signal start - tolerance, signal end + max latency],
#   - with kernels only (--chrome-kernel-logging) the kernel starts of the same
#     iteration on all devices must be within max latency of each other.
#
# Limits can be overridden with TIMESTAMP_SYNC_TOLERANCE_US and
# TIMESTAMP_SYNC_MAX_LATENCY_US environment variables or command line options.

import argparse
import json
import os
import sys

KERNEL_NAME = "TimestampSyncKernel"
SIGNAL_NAME = "zeEventHostSignal"
ITT_ITERATION_NAME = "TimestampSync::Iteration"
DEFAULT_ITERATIONS = 10  # keep in sync with main.cpp
EXECUTABLES = ("ze_timestamp_sync")


def iterations_from_cmd(cmd):
  # Only look at the application options, vtune-lite options come before the executable.
  if cmd:
    app = [i for i, arg in enumerate(cmd)
           if os.path.basename(arg).removesuffix(".exe") in EXECUTABLES]
    if app:
      app_args = cmd[app[-1] + 1:]
      for i, arg in enumerate(app_args[:-1]):
        if arg in ("-i", "--iterations"):
          return int(app_args[i + 1])
  return DEFAULT_ITERATIONS


def load_trace(filename):
  with open(filename, "r") as fp:
    data = json.loads(fp.read(), strict=False)
  if isinstance(data, dict):
    if "traceEvents" not in data:
      return None  # not a trace, e.g. run_config.json
    events = data["traceEvents"]
  else:
    events = data

  process_names = {}
  kernels = {}  # device pid -> [(start, end)]
  signals = []  # [(start, end)]
  epoch_signal_us = []
  base_ns = 0  # trace "ts" is relative to this; legacy traces carry no base and are absolute
  for e in events:
    ph = e.get("ph")
    if ph == "M" and e.get("name") == "process_name":
      process_names[e["pid"]] = e["args"]["name"]
    elif ph == "M" and e.get("name") == "trace_ts_base_ns":
      base_ns = e["args"]["base_ns"]
    elif ph == "X":
      name = e.get("name", "")
      if e.get("cat") == "gpu_op" and name.startswith(KERNEL_NAME):
        kernels.setdefault(e["pid"], []).append((e["ts"], e["ts"] + e["dur"]))
      elif e.get("cat") == "cpu_op" and name == SIGNAL_NAME:
        signals.append((e["ts"], e["ts"] + e["dur"]))
      elif e.get("cat") == "cpu_op" and name == ITT_ITERATION_NAME:
        epoch_signal_us.append(e.get("args").get("epoch_signal")[0] / 1000.0)
  for pid in kernels:
    kernels[pid].sort()
  signals.sort()
  # the app's epoch_signal is absolute wall-clock ns: put it on the trace's time base
  epoch_signal_us = sorted(t - base_ns / 1000.0 for t in epoch_signal_us)
  return {process_names.get(pid, str(pid)): v for pid, v in kernels.items()}, signals, epoch_signal_us


def check_file(filename, iterations, tolerance_us, max_latency_us):
  trace = load_trace(filename)
  if trace is None:
    return None
  kernels, signals, epoch_signal_us = trace
  print(f"[INFO] Checking {filename}: {len(kernels)} device(s), {len(signals)} host signal(s) {len(epoch_signal_us)} signal timestamps from app")

  if not kernels:
    print(f"[ERROR] No {KERNEL_NAME} found in {filename}")
    return False

  ok = True
  for device, starts in kernels.items():
    if len(starts) != iterations:
      print(f"[ERROR] {device}: {len(starts)} kernel(s) found, expected {iterations}")
      ok = False
  if not ok:
    return False

  if signals and len(signals) != iterations:
    print(f"[ERROR] {len(signals)} {SIGNAL_NAME} call(s) found, expected {iterations}")
    return False

  if epoch_signal_us and len(epoch_signal_us) != iterations:
    print(f"[ERROR] {len(epoch_signal_us)} {ITT_ITERATION_NAME} call(s) found, expected {iterations}")
    return False

  devices = sorted(kernels.keys())
  for i, device in enumerate(devices):
    print(f"[INFO] D{i}: {device}")
  if signals:
    print("[INFO] kernel start relative to host signal start (us)\n")
    print("[INFO] iter " + " ".join(f"{'D' + str(i):>10}" for i in range(len(devices)))
          + (f" {'signal_dur':>10}" if signals else "")
          + f" {'max_shift':>10}")
  else:
    print("[INFO] kernel start relative to the earliest device start (us)\n")
    print("[INFO] iter " + " ".join(f"{'D' + str(i):>10}" for i in range(len(devices)))
          + f" {'max_shift':>10}")

  for it in range(iterations):
    starts = [kernels[d][it][0] for d in devices]
    if signals:
      ref, signal_end = signals[it]
      deltas = [s - ref for s in starts]
      max_shift = max(starts) - min(starts)
      print(f"[INFO] {it:4} " + " ".join(f"{d:10.3f}" for d in deltas) + f" {signal_end - ref:10.3f}" + f" {max_shift:10.3f}")
      if epoch_signal_us:
        trace_sys_diff = abs(epoch_signal_us[it] - ref)
        if trace_sys_diff > 40.0:
          print(f"[ERROR] interation {it}: gap between system signal time from app and timestamp from trace is larger than 40us ({trace_sys_diff}), app:{epoch_signal_us[it]}, trace:{ref}")
          ok = False
      for d, delta, start in zip(devices, deltas, starts):
        if delta < -tolerance_us:
          print(f"[ERROR] iteration {it}: {d} kernel started {delta:.3f} us after host signal "
                f"(tolerance {tolerance_us} us)")
          ok = False
        elif start - signal_end > max_latency_us:
          print(f"[ERROR] iteration {it}: {d} kernel started {start - signal_end:.3f} us after host signal "
                f"returned (max latency {max_latency_us} us)")
          ok = False
    else:
      ref = min(starts)
      deltas = [s - ref for s in starts]
      max_shift = max(starts) - min(starts)
      print(f"[INFO] {it:4} " + " ".join(f"{d:10.3f}" for d in deltas)  + f" {max_shift:10.3f}")
      if max(deltas) > max_latency_us:
        print(f"[ERROR] iteration {it}: kernel starts spread over {max(deltas):.3f} us across devices "
              f"(max latency {max_latency_us} us)")
        ok = False
  return ok


def resolve_trace_file(filename):
  # run_test.py renames the trace after vtune-lite reports it (to output_<scenario>_<name>),
  # so look for the renamed file when the reported one is gone.
  if os.path.exists(filename):
    return filename
  directory = os.path.dirname(filename) or "."
  base = os.path.basename(filename)
  if os.path.isdir(directory):
    for f in sorted(os.listdir(directory)):
      if f.startswith("output") and f.endswith("_" + base):
        return os.path.join(directory, f)
  return None


def main():
  parser = argparse.ArgumentParser(description="Check host/device timestamp synchronization in (ze_)timestamp_sync traces.")
  parser.add_argument("output_files", nargs="+", help="output files")
  parser.add_argument("--tolerance-us", type=float,
                      default=float(os.environ.get("TIMESTAMP_SYNC_TOLERANCE_US", "10")),
                      help="allowed kernel start before host signal start in us")
  parser.add_argument("--max-latency-us", type=float,
                      default=float(os.environ.get("TIMESTAMP_SYNC_MAX_LATENCY_US", "1000")),
                      help="allowed kernel start after host signal end in us")
  parser.add_argument("--cmd", type=str, nargs=argparse.REMAINDER, help="vtune-lite command")
  args = parser.parse_args()

  iterations = iterations_from_cmd(args.cmd)
  checked = 0
  ok = True
  for filename in args.output_files:
    if not filename.endswith(".json"):
      continue
    filename = resolve_trace_file(filename)
    if filename is None:
      continue
    result = check_file(filename, iterations, args.tolerance_us, args.max_latency_us)
    if result is None:
      continue
    checked += 1
    if not result:
      ok = False

  if checked == 0:
    print("[ERROR] No chrome trace (.json) found in: " + " ".join(args.output_files))
    return 1
  return 0 if ok else 1


if __name__ == "__main__":
  sys.exit(main())
