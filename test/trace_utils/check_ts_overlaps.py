# ==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

"""Find partially overlapping complete ('X') events on one pid/tid in a Chrome trace.

Overlaps are split in two classes (UNITRACEI-332):
  - rounding: the file's own "ts"/"dur" text does not overlap, but they do once the timestamps
    go through a double the way Perfetto reads them (us * 1000 -> ns, a double of ~1.8e18
    has 256 ns resolution). Producer precision bug; must be 0.
  - real: they overlap in the file itself (decimal-exact). Not a precision issue.

Exit status: 1 if any rounding overlap, else 0.
Usage: check_ts_overlaps.py <chrome_trace.json> [--show N]
"""

import argparse
import json
import sys
from collections import defaultdict
from decimal import Decimal


def perfetto_ns(us):
    """ts as Perfetto sees it: a double us, times 1000, truncated to int64 ns."""
    return int(float(us) * 1000.0)


def partial_overlaps(events, key):
    """Pairs (prev, cur) on one track where cur starts inside prev but ends after it.

    Full nesting is legal for Perfetto; only partial overlap is flagged."""
    out = []
    stack = []
    for ev in sorted(events, key=lambda e: (key(e)[0], -key(e)[1])):
        s, e = key(ev)
        while stack and key(stack[-1])[1] <= s:
            stack.pop()
        if stack and e > key(stack[-1])[1]:
            out.append((stack[-1], ev))
        # Keep a crossing event on the stack too: dropping it would hide a later overlap
        # against it (a rounding-only one in particular) and let the checker exit 0.
        stack.append(ev)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("trace")
    ap.add_argument("--show", type=int, default=5)
    a = ap.parse_args()

    with open(a.trace) as f:
        data = json.load(f, parse_float=Decimal, parse_int=Decimal)
    events = data["traceEvents"] if isinstance(data, dict) else data
    tracks = defaultdict(list)
    n = 0
    for ev in events:
        if ev.get("ph") == "X" and "ts" in ev and "dur" in ev:
            tracks[(ev.get("pid"), ev.get("tid"))].append(ev)
            n += 1

    exact = lambda e: (e["ts"], e["ts"] + e["dur"])
    sim = lambda e: (perfetto_ns(e["ts"]), perfetto_ns(e["ts"]) + perfetto_ns(e["dur"]))
    real, rounding = [], []
    for events_on_track in tracks.values():
        real_ids = {(id(p), id(c)) for p, c in partial_overlaps(events_on_track, exact)}
        real += [(p, c) for p, c in partial_overlaps(events_on_track, exact)]
        rounding += [(p, c) for p, c in partial_overlaps(events_on_track, sim)
                     if (id(p), id(c)) not in real_ids]

    print(f"{n} X events on {len(tracks)} tracks")
    print(f"real partial overlaps (in the file itself): {len(real)}")
    print(f"rounding-induced overlaps (Perfetto double/256ns): {len(rounding)}")
    for title, lst in (("real", real), ("rounding", rounding)):
        for p, c in lst[:a.show]:
            print(f"  [{title}] {p.get('name', '<unnamed>')} ts={p['ts']} dur={p['dur']}  vs  {c.get('name', '<unnamed>')} ts={c['ts']} dur={c['dur']}")
    return 1 if rounding else 0


if __name__ == "__main__":
    sys.exit(main())
