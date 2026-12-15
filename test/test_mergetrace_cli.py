#==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================
"""vtune-lite-mergetrace as a command: its exit status and output file follow the
merge, for Perfetto and JSON inputs alike (regression: a missing .pftrace input
once left an empty output and exit 0)."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from vtune_lite_tools import mergetrace


def run_cli(argv):
    with patch.object(sys, "argv", ["vtune-lite-mergetrace"] + argv):
        try:
            return mergetrace.main()
        except SystemExit as exit_:
            return exit_.code


class MergetraceCliTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.cwd = os.getcwd()
        os.chdir(self.root)

    def tearDown(self):
        os.chdir(self.cwd)
        self.dir.cleanup()

    def pftrace(self, name, payload):
        path = self.root / name
        path.write_bytes(payload)
        return str(path)

    def test_perfetto_inputs_concatenate_and_exit_0(self):
        a = self.pftrace("rank0.pftrace", b"\x0a\x03abc")
        b = self.pftrace("rank1.pftrace", b"\x0a\x02de")
        out = self.root / "all.pftrace"
        self.assertEqual(run_cli([a, b, "-o", str(out)]), 0)
        self.assertEqual(out.read_bytes(), b"\x0a\x03abc\x0a\x02de")

    def test_missing_perfetto_input_exits_1_and_writes_nothing(self):
        a = self.pftrace("rank0.pftrace", b"\x0a\x03abc")
        out = self.root / "all.pftrace"
        self.assertEqual(run_cli([a, str(self.root / "missing.pftrace"), "-o", str(out)]), 1)
        self.assertFalse(out.exists())

    def test_default_output_follows_the_input_format(self):
        a = self.pftrace("rank0.pftrace", b"\x0a\x03abc")
        self.assertEqual(run_cli([a]), 0)
        self.assertTrue((self.root / "vtune-lite.all.pftrace").is_file())
        self.assertFalse((self.root / "vtune-lite.all.json").exists())

    def test_mixed_formats_are_rejected(self):
        a = self.pftrace("rank0.pftrace", b"\x0a\x03abc")
        j = self.root / "rank1.json"
        j.write_text(json.dumps({"traceEvents": []}))
        self.assertEqual(run_cli([a, str(j), "-o", "x.pftrace"]), 1)

    def test_json_inputs_merge_and_exit_0(self):
        events = [{"ph": "X", "name": "k", "ts": 1, "dur": 2, "pid": 1, "tid": 1}]
        for name in ("a.json", "b.json"):
            (self.root / name).write_text(json.dumps({"traceEvents": events}))
        self.assertEqual(run_cli([str(self.root / "a.json"), str(self.root / "b.json"), "-o", "all.json"]), 0)
        merged = json.loads((self.root / "all.json").read_text())
        self.assertEqual(len(merged["traceEvents"]), 2)

    def test_json_inputs_with_different_ts_bases_are_realigned(self):
        # UNITRACEI-332: ts is relative to a per-file base; the same instant must get the same ts.
        day = 30 * 24 * 3600 * 10**9
        meta = lambda b: {"ph": "M", "name": "trace_ts_base_ns", "pid": 1, "args": {"base_ns": b}}
        a = [meta(5 * day), {"ph": "X", "name": "a", "ts": 10.5, "dur": 1, "pid": 1, "tid": 1}]
        # same instant as a's event, expressed against the base one period earlier
        b = [meta(4 * day), {"ph": "X", "name": "b", "ts": 10.5 + day / 1000.0, "dur": 1, "pid": 2, "tid": 2}]
        (self.root / "a.json").write_text(json.dumps({"traceEvents": a}))
        (self.root / "b.json").write_text(json.dumps({"traceEvents": b}))
        self.assertEqual(run_cli([str(self.root / "a.json"), str(self.root / "b.json"), "-o", "all.json"]), 0)
        ev = json.loads((self.root / "all.json").read_text())["traceEvents"]
        xs = {e["name"]: e["ts"] for e in ev if e["ph"] == "X"}
        self.assertEqual(xs["a"], xs["b"])
        self.assertTrue(all(e["args"]["base_ns"] == 5 * day for e in ev if e["ph"] == "M"))

    def test_legacy_and_based_inputs_are_aligned_in_either_order(self):
        # a legacy trace has absolute ts (base 0); it must meet a based trace on the same axis
        base = 5 * 30 * 24 * 3600 * 10**9
        meta = {"ph": "M", "name": "trace_ts_base_ns", "pid": 1, "args": {"base_ns": base}}
        based = [meta, {"ph": "X", "name": "new", "ts": 10.5, "dur": 1, "pid": 1, "tid": 1}]
        legacy = [{"ph": "X", "name": "old", "ts": base / 1000.0 + 10.5, "dur": 1, "pid": 2, "tid": 2}]
        (self.root / "n.json").write_text(json.dumps({"traceEvents": based}))
        (self.root / "l.json").write_text(json.dumps({"traceEvents": legacy}))
        for order in (("n.json", "l.json"), ("l.json", "n.json")):
            argv = [str(self.root / f) for f in order] + ["-o", "all.json"]
            self.assertEqual(run_cli(argv), 0)
            ev = json.loads((self.root / "all.json").read_text())["traceEvents"]
            xs = {e["name"]: e["ts"] for e in ev if e["ph"] == "X"}
            self.assertEqual(xs["old"], xs["new"])
            self.assertEqual(len(ev), 3)

    def test_json_inputs_without_ts_base_are_left_alone(self):
        ev = [{"ph": "X", "name": "k", "ts": 7.25, "dur": 1, "pid": 1, "tid": 1}]
        (self.root / "a.json").write_text(json.dumps({"traceEvents": ev}))
        self.assertEqual(run_cli([str(self.root / "a.json"), "-o", "all.json"]), 0)
        self.assertEqual(json.loads((self.root / "all.json").read_text())["traceEvents"][0]["ts"], 7.25)


if __name__ == "__main__":
    unittest.main()
