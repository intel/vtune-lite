# ==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

"""Regression test for check_ts_overlaps.partial_overlaps (UNITRACEI-332)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_ts_overlaps import partial_overlaps, perfetto_ns  # noqa: E402

T = 1800000000000000


class CrossingEventStaysOnStack(unittest.TestCase):
    def test_rounding_overlap_after_real_overlap_is_found(self):
        a, b, c = (dict(name=n, ts=t, dur=d) for n, t, d in (("A", T, 5), ("B", T + 3, 7), ("C", T + 10, 1)))
        evs = [a, b, c]
        exact = lambda e: (e["ts"], e["ts"] + e["dur"])
        sim = lambda e: (perfetto_ns(e["ts"]), perfetto_ns(e["ts"]) + perfetto_ns(e["dur"]))
        self.assertEqual([(a, b)], partial_overlaps(evs, exact))
        self.assertIn((b, c), partial_overlaps(evs, sim))

    def test_crossing_with_earlier_active_interval_is_found(self):
        # A=(T,10) B=(T+3,17) C=(T+10,1): exactly C touches A's end, but in ns A/C overlap.
        a, b, c = (dict(name=n, ts=t, dur=d) for n, t, d in (("A", T, 10), ("B", T + 3, 17), ("C", T + 10, 1)))
        evs = [a, b, c]
        exact = lambda e: (e["ts"], e["ts"] + e["dur"])
        sim = lambda e: (perfetto_ns(e["ts"]), perfetto_ns(e["ts"]) + perfetto_ns(e["dur"]))
        self.assertEqual([(a, b)], partial_overlaps(evs, exact))
        self.assertIn((a, c), partial_overlaps(evs, sim))

    def test_real_crossings_with_two_active_intervals_are_all_reported(self):
        a, b, c = (dict(name=n, ts=t, dur=d) for n, t, d in (("A", 0, 10), ("B", 1, 10), ("C", 2, 20)))
        exact = lambda e: (e["ts"], e["ts"] + e["dur"])
        self.assertEqual({("A", "B"), ("A", "C"), ("B", "C")},
                         {(p["name"], q["name"]) for p, q in partial_overlaps([a, b, c], exact)})


if __name__ == "__main__":
    unittest.main()
