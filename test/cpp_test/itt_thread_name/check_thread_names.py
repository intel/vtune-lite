# ==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

# Checks that __itt_thread_set_name labels the host rows of the trace (doc/itt.md).
# Runs the itt_thread_name workload under vtune-lite in each of its modes, in JSON
# and .pftrace, and reads the row names back.
# Usage: check_thread_names.py <vtune-lite> <test-bin-dir>

import glob
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "trace_utils"))
import trace_compare  # noqa: E402

errors = []


def check(ok, message):
    if not ok:
        errors.append(message)


def run(vtune_lite, app, out_dir, fmt, mode="", extra=(), itt=True):
    # Returns the traces of one run.
    os.makedirs(out_dir)
    cmd = ([vtune_lite] + (["--chrome-itt-logging"] if itt else []) + ["--output-format", fmt,
           "--output-dir-path", out_dir] + list(extra) + [app] + ([mode] if mode else []))
    print("[INFO] running: " + " ".join(cmd[1:]))  # the log shows which modes ran
    result = subprocess.run(cmd, capture_output=True, text=True)
    ext = "pftrace" if fmt == "protobuf" else "json"
    files = sorted(glob.glob(os.path.join(out_dir, "*." + ext)))
    if result.returncode != 0 or not files:
        errors.append("{} exited {} and wrote {} trace(s)\n{}".format(
            " ".join(cmd), result.returncode, len(files), result.stderr))
    return files


def read_trace(fmt, path):
    # The host slices as (task, tid, start time), and the names written for each thread, oldest
    # first: one per __itt_thread_set_name call. A .pftrace track header with no name is left out.
    slices, written = [], {}
    if fmt == "json":
        with open(path, encoding="utf-8") as f:
            try:
                events = json.load(f)["traceEvents"]
            except ValueError as ex:
                errors.append("{}: not valid JSON: {}".format(path, ex))
                return slices, {}
        for e in events:
            if e.get("ph") == "M" and e.get("name") == "thread_name":
                written.setdefault(e["tid"], []).append((e.get("ts", 0), e["args"]["name"]))
            elif e.get("ph") == "X" and e.get("cat") == "cpu_op":
                slices.append((e["name"].split("::")[-1], e["tid"], e["ts"]))
    else:
        pb = trace_compare._import_perfetto_trace_pb2()
        trace = pb.Trace()
        with open(path, "rb") as f:
            trace.ParseFromString(f.read())
        tids = {}
        for p in trace.packet:
            if p.HasField("track_descriptor") and p.track_descriptor.HasField("thread"):
                d = p.track_descriptor
                tids[d.uuid] = d.thread.tid
                if d.thread.thread_name:
                    written.setdefault(d.thread.tid, []).append((p.timestamp, d.thread.thread_name))
            elif p.HasField("track_event") and p.track_event.type == pb.TrackEvent.TYPE_SLICE_BEGIN:
                e = p.track_event
                slices.append((e.name.split("::")[-1], tids.get(e.track_uuid), p.timestamp))
    names = {tid: [n for _, n in sorted(h, key=lambda x: x[0])] for tid, h in written.items()}
    return slices, names


def label(names, tid):
    # The row's label as Perfetto shows it: the name with the latest timestamp.
    return names[tid][-1] if names.get(tid) else None


def default_label(tid):
    # Every row starts with this, written when the thread's buffer is created, in both formats.
    return "Thread {}".format(tid)


def one(slices, task, where):
    # The tid of a task that runs once.
    found = [s for s in slices if s[0] == task]
    if len(found) != 1:
        errors.append("{}: expected one {}, found {}".format(where, task, len(found)))
        return None
    return found[0][1]


def expect(where, row, names, expected):
    # |expected| lists the names set on the row, in order. None for a row that got none.
    check(names == expected, "{}: the {} row has names {!r}, expected {!r}".format(where, row, names, expected))


def check_default(fmt, path):
    where = "default " + fmt
    slices, names = read_trace(fmt, path)
    for task, set_names in (("main_task", ["main thread"]),
                            ("named_task", ['worker "one"']),
                            ("late_task", ["named late"]),
                            ("unnamed_task", [])):
        tid = one(slices, task, where)
        if tid is not None:
            expect(where, task, names.get(tid), [default_label(tid)] + set_names)


def check_rename(fmt, path, flushed):
    # The thread gets 3 names. All its tasks stay on one row, each name is written in order after the
    # default label, and the last one labels the row. Also with buffer size 0, when the tasks are
    # written during the run.
    where = "rename {}{}".format(fmt, " flushed" if flushed else "")
    slices, names = read_trace(fmt, path)
    tids = {one(slices, task, where) for task in ("first_task", "second_task", "third_task")}
    if None in tids:
        return
    check(len(tids) == 1, "{}: the tasks are on {} rows, expected one".format(where, len(tids)))
    if len(tids) == 1:
        tid = tids.pop()
        expect(where, "renamed", names.get(tid), [default_label(tid), "renamed", "renamed again", "final name"])


def check_detach(fmt, path):
    # Run with --start-paused, so __itt_detach writes and closes the trace right away. A name set
    # after that is dropped, nothing else is recorded, and the file stays valid.
    where = "detach " + fmt
    slices, names = read_trace(fmt, path)
    tid = one(slices, "detach_task", where)
    if tid is not None:
        expect(where, "detach_task", names.get(tid), [default_label(tid), "before detach"])
    check(not any(task == "ignored_task" for task, _, _ in slices), where + ": a task after detach was recorded")


def check_l0(fmt, path):
    # Run without --chrome-itt-logging. Both zeDriverGet calls of the worker, the one before the
    # name too, are on the row named after it.
    where = "l0 " + fmt
    slices, names = read_trace(fmt, path)
    tids = {tid for _, tid, _ in slices if label(names, tid) == "l0 worker"}
    check(len(tids) == 1, "{}: expected one row named 'l0 worker', found {}".format(where, len(tids)))
    if len(tids) == 1:
        calls = [task for task, tid, _ in slices if tid in tids and task == "zeDriverGet"]
        check(len(calls) == 2, "{}: expected 2 zeDriverGet on the worker row, found {}".format(where, len(calls)))


def main():
    if len(sys.argv) != 3:
        print("[ERROR] usage: {} <vtune-lite> <test-bin-dir>".format(sys.argv[0]), file=sys.stderr)
        return 1
    vtune_lite = sys.argv[1]
    exe = "itt_thread_name.exe" if platform.system() == "Windows" else "itt_thread_name"
    app = os.path.join(sys.argv[2], "itt_thread_name", exe)
    if not os.path.exists(app):
        print("[ERROR] {} not found".format(app), file=sys.stderr)
        return 1

    work = tempfile.mkdtemp(prefix="itt_thread_name_")
    for fmt in ("json", "protobuf"):
        for path in run(vtune_lite, app, os.path.join(work, "default_" + fmt), fmt):
            check_default(fmt, path)
        for path in run(vtune_lite, app, os.path.join(work, "rename_" + fmt), fmt, "rename"):
            check_rename(fmt, path, flushed=False)
        for path in run(vtune_lite, app, os.path.join(work, "rename_flushed_" + fmt), fmt, "rename",
                        ["--chrome-event-buffer-size", "0"]):
            check_rename(fmt, path, flushed=True)
        for path in run(vtune_lite, app, os.path.join(work, "detach_" + fmt), fmt, "detach",
                        ["--start-paused"]):
            check_detach(fmt, path)
        for path in run(vtune_lite, app, os.path.join(work, "l0_" + fmt), fmt, "l0",
                        ["--chrome-call-logging"], itt=False):
            check_l0(fmt, path)

    if errors:
        for message in errors:
            print("[ERROR] " + message, file=sys.stderr)
        print("[INFO] the traces are kept in " + work, file=sys.stderr)
        return 1
    shutil.rmtree(work, ignore_errors=True)
    print("[INFO] PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
