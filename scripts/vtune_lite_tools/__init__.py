#==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================
"""The vtune-lite command-line tools.

view          vtune-lite-view         viewer for recorded timelines and metrics (man 1)
mergetrace    vtune-lite-mergetrace   merges Chrome JSON or Perfetto traces (man 1)
perfmetrics   vtune-lite-perfmetrics  hardware metric analysis and metrics server (man 1)
perfdashboard                         the counter dashboard behind vtune-lite-view --dashboard
addrasm                               annotates kernel assembly with instruction addresses
summary                               per-category time and call totals from summaries
summary.categorize                    converts a category schema (INI) to the JSON summary reads

The first three are installed as commands; the others are run as
python3 -m vtune_lite_tools.<module>.

Installed as a private package under <prefix>/share/vtune-lite/python; the entry
points in <prefix>/bin put that directory on sys.path. From the source tree run
scripts/vtune-lite-<command> (links to scripts/vtune-lite-tool, which also takes
the tool as its first argument), the same commands in a build tree
(build/scripts/vtune-lite-<command>), or python3 -m vtune_lite_tools.<module> with
scripts/ on the path.
"""
