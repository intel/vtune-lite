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


if __name__ == "__main__":
    unittest.main()
