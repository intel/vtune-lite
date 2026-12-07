#!/usr/bin/env python3
# ==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================
"""Nightly maintenance of doc/security_validation_plan.md.

Replaces the per-pull-request gate: nothing blocks a merge, and once a day this
script brings the plan back in line with the tree and records how the day's
merged pull requests relate to it.

1. Plan integrity (.github/scripts/check_security_validation_plan.py, check_plan): every
   automated row must name something CI runs and every SV id must have a row.
2. Mechanical repair: a test that was renamed (a tests.txt section, a
   test/cpp_test directory or a CI step) is re-pointed when exactly one close
   match exists. Anything else is reported, never guessed.
3. Traceability log (doc/security_validation_log.md): every pull request merged
   since the last entry that touched a security-relevant path gets one row --
   plan updated / the SV ids its description names / untraced -- so the
   per-release security validation review has the list without anyone
   being blocked.
4. --github: with GITHUB_TOKEN and GITHUB_REPOSITORY, commit the changes on a
   bot branch, open or update the maintenance pull request, and post what could
   not be repaired on the tracking issue. This mode is armed only when the
   environment variable VTUNE_LITE_SECURITY_VALIDATION_NIGHTLY is "1": the
   workflow takes it from a repository variable that exists on the internal
   repository alone, so a public mirror of the tree runs nothing.

    .github/scripts/security_validation_nightly.py            # repair + log, print a summary
    .github/scripts/security_validation_nightly.py --check    # report only, exit 1 on drift
    .github/scripts/security_validation_nightly.py --github   # as in CI

Exit status: 0, or 1 with --check when the plan or the log would change.
"""
import argparse
import datetime
import difflib
import fnmatch
import json
import os
import re
# git only, with fixed argument lists (see git()).
import subprocess  # nosec B404
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_security_validation_plan as plan_check  # noqa: E402

LOG = "doc/security_validation_log.md"
LOG_HEADER = """# Security validation log

Written by `.github/scripts/security_validation_nightly.py` (workflow `Security
validation nightly`). One row per merged pull request that touched a
security-relevant path (`SECURITY_RELEVANT` in
`.github/scripts/check_security_validation_plan.py`), newest first. *Coverage* is what
the pull request stated: the `SV` tests named in its description, `plan` when
it updated `doc/security_validation_plan.md`, `none - <reason>` when it said
no test is affected, or **untraced** when it said nothing; an id that is not
a row of the plan is marked `(not in plan)` and counts as untraced. Untraced
rows are reviewed at the per-release security validation review; add the
missing `SV` row or a reason then. The log is kept in the tree on purpose, so
it is versioned with the code it describes; its pull request numbers and
logins refer to the development repository.

| Merged | PR | Author | Security-relevant files | Coverage |
| ------ | -- | ------ | ----------------------- | -------- |
"""
TRACKING_ISSUE_TITLE = "Security validation plan: nightly maintenance"
BOT_BRANCH = "bot/security-validation"
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
ARM_VAR = "VTUNE_LITE_SECURITY_VALIDATION_NIGHTLY"
# How far back the first run (empty log) looks for merged pull requests.
FIRST_RUN_DAYS = 30
NOT_IN_TREE = re.compile(r"^(?P<plan>\S+): (?P<sv>SV-\d{2}) refers to `(?P<name>[^`]+)`, which is not ")


# ---------------------------------------------------------------- plan repair

def repair_plan(root):
    """Re-point renamed tests in the plan. Returns (fixes, remaining_problems)."""
    plan_path = os.path.join(root, plan_check.PLAN)
    text = plan_check.read(plan_path)
    sections, dirs, steps = plan_check.known_targets(root)
    candidates = sorted(sections | dirs | steps)
    fixes = []
    for problem in plan_check.check_plan(root):
        m = NOT_IN_TREE.match(problem)
        if not m:
            continue
        name = m.group("name")
        short = name.split("/")[-1]
        close = difflib.get_close_matches(short, candidates, n=2, cutoff=0.75)
        if len(close) != 1:
            continue  # ambiguous or no match: leave it for a person
        new = name[: -len(short)] + close[0] if name.endswith(short) else close[0]
        # Only the row of that SV id, and only the backticked name.
        row_re = re.compile(r"^(\| " + re.escape(m.group("sv")) + r" \|.*)$", re.MULTILINE)
        row = row_re.search(text)
        if not row:
            continue
        fixed_row = row.group(1).replace(f"`{name}`", f"`{new}`")
        if fixed_row != row.group(1):
            text = text[: row.start(1)] + fixed_row + text[row.end(1):]
            fixes.append(f"{m.group('sv')}: `{name}` -> `{new}`")
    if fixes:
        with open(plan_path, "w", encoding="utf-8") as f:
            f.write(text)
    return fixes, plan_check.check_plan(root)


# ------------------------------------------------------------ traceability log

def github(path, token, method="GET", data=None, repo=None):
    url = path if path.startswith("https://") else f"https://api.github.com/repos/{repo}/{path}"
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method=method, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        **({"Content-Type": "application/json"} if body else {})})
    # url is always https://api.github.com (built above or from a GitHub API response).
    with urllib.request.urlopen(req, timeout=60) as r:  # nosec B310
        return json.load(r) if r.status != 204 else None


def merged_prs(repo, token, since):
    """Pull requests merged after `since` (datetime), with their file lists."""
    q = urllib.parse.quote(f"repo:{repo} is:pr is:merged merged:>={since:%Y-%m-%dT%H:%M:%SZ}")
    items, page = [], 1
    while True:
        res = github(f"https://api.github.com/search/issues?q={q}&per_page=100&page={page}", token)
        items += res["items"]
        if len(items) >= res["total_count"] or not res["items"]:
            break
        page += 1
    prs = []
    for it in items:
        n = it["number"]
        pr = github(f"pulls/{n}", token, repo=repo)
        files, page = [], 1
        while True:
            chunk = github(f"pulls/{n}/files?per_page=100&page={page}", token, repo=repo)
            for f in chunk:
                files.append(f["filename"])
                # A rename out of a security-relevant directory removes a
                # traced path; the old name is what matches the pattern.
                if f.get("previous_filename"):
                    files.append(f["previous_filename"])
            if len(chunk) < 100:
                break
            page += 1
        prs.append({"number": n, "title": pr["title"], "body": pr["body"] or "",
                    "author": pr["user"]["login"], "merged_at": pr["merged_at"], "files": files})
    return sorted(prs, key=lambda p: p["merged_at"])


UNTRACED = "**untraced**"


def cell(text):
    """Markdown table cell text: a literal | would end the cell."""
    return text.replace("|", "/")


def coverage_of(pr, plan_ids):
    """Coverage cell for the log, and whether the row counts as untraced."""
    if plan_check.PLAN in pr["files"]:
        return "plan", False
    m = plan_check.TRACE_LINE.search(pr["body"])
    if not m:
        return UNTRACED, True
    if m.group("ids"):
        # TRACE_LINE matches case-insensitively; normalise so `sv-31` is kept.
        ids = re.findall(r"SV-\d{2}", m.group("ids").upper())
        unknown = [sv for sv in ids if sv not in plan_ids]
        shown = [sv + (" (not in plan)" if sv in unknown else "") for sv in ids]
        return ", ".join(shown), bool(unknown)
    return cell("none - " + m.group("why").strip()), False


def plan_ids(root):
    return {r[0] for r in plan_check.table_rows(plan_check.read(os.path.join(root, plan_check.PLAN)), "ID ")}


def read_log(root):
    path = os.path.join(root, LOG)
    if not os.path.isfile(path):
        return LOG_HEADER, set(), None
    text = plan_check.read(path)
    logged = {int(n) for n in re.findall(r"^\| [^|]+ \| #(\d+) ", text, re.MULTILINE)}
    dates = re.findall(r"^\| (\d{4}-\d{2}-\d{2}) \| #", text, re.MULTILINE)
    last = datetime.datetime.strptime(max(dates), "%Y-%m-%d") if dates else None
    return text, logged, last


def relevant_files(pr):
    return [f for f in pr["files"] if any(fnmatch.fnmatch(f, pat) for pat in plan_check.SECURITY_RELEVANT)]


def update_log(root, prs):
    """Add one row per not-yet-logged security-relevant PR, newest first.
    Returns [(pr, untraced)] for the rows added."""
    text, logged, _ = read_log(root)
    ids = plan_ids(root)
    added = []
    new_rows = []
    for pr in prs:
        if pr["number"] in logged:
            continue
        relevant = relevant_files(pr)
        if not relevant:
            continue
        shown = ", ".join(f"`{cell(f)}`" for f in relevant[:4]) + (f" (+{len(relevant) - 4})" if len(relevant) > 4 else "")
        coverage, untraced = coverage_of(pr, ids)
        new_rows.append(f"| {pr['merged_at'][:10]} | #{pr['number']} {cell(pr['title'])} "
                        f"| @{cell(pr['author'])} | {shown} | {coverage} |")
        added.append((pr, untraced))
    if new_rows:
        # Re-sort the whole table (date, then PR number, descending) so a
        # backfill with --since lands in order rather than on top.
        head_end = text.index("\n", text.index("| ------ |")) + 1
        head, body = text[:head_end], text[head_end:]
        rows = [ln for ln in body.splitlines() if ln.startswith("| ")] + new_rows
        rest = [ln for ln in body.splitlines() if not ln.startswith("| ")]

        def key(ln):
            m = re.match(r"^\| (\d{4}-\d{2}-\d{2}) \| #(\d+) ", ln)
            return (m.group(1), int(m.group(2))) if m else ("", 0)
        rows.sort(key=key, reverse=True)
        text = head + "\n".join(rows) + "\n" + ("\n".join(rest).strip("\n") + "\n" if any(rest) else "")
        with open(os.path.join(root, LOG), "w", encoding="utf-8") as f:
            f.write(text)
    return added


# ------------------------------------------------------------------ GitHub I/O

def git(root, *args, check=True):
    # Fixed program name and argument list; no shell.
    return subprocess.run(["git", *args], cwd=root, check=check, text=True,  # nosec B603 B607
                          capture_output=True).stdout.strip()


def tracking_issue(repo, token, assignee):
    q = urllib.parse.quote(f'repo:{repo} is:issue in:title "{TRACKING_ISSUE_TITLE}"')
    res = github(f"https://api.github.com/search/issues?q={q}&per_page=5", token)
    for it in res["items"]:
        if it["title"] == TRACKING_ISSUE_TITLE:
            if it["state"] != "open":
                github(f"issues/{it['number']}", token, "PATCH", {"state": "open"}, repo)
            return it["number"]
    issue = github("issues", token, "POST", {
        "title": TRACKING_ISSUE_TITLE,
        "body": "Opened by `.github/scripts/security_validation_nightly.py`. The nightly run comments here "
                "when `doc/security_validation_plan.md` has drift it cannot repair mechanically, "
                "and opens a pull request from branch `" + BOT_BRANCH + "` for what it can.",
        "assignees": [assignee] if assignee else [],
        "labels": ["documentation"]}, repo)
    return issue["number"]


def last_bot_report(repo, token, issue):
    """Body of the newest nightly comment on the issue, without its date line."""
    comments = github(f"issues/{issue}/comments?per_page=100", token, repo=repo)
    for c in reversed(comments):
        if c["body"].startswith("Nightly run "):
            return c["body"].split("\n\n", 1)[1] if "\n\n" in c["body"] else ""
    return None


def open_or_update_pr(root, repo, token, issue, summary):
    git(root, "config", "user.name", BOT_NAME)
    git(root, "config", "user.email", BOT_EMAIL)
    git(root, "checkout", "-B", BOT_BRANCH)
    git(root, "add", plan_check.PLAN, LOG)
    today = datetime.date.today().isoformat()
    msg = (f"[#{issue}] Security validation: nightly maintenance {today}\n\n{summary}\n\n"
           f"Signed-off-by: {BOT_NAME} <{BOT_EMAIL}>")
    git(root, "commit", "-m", msg)
    git(root, "push", "--force", "origin", BOT_BRANCH)
    owner = repo.split("/")[0]
    existing = github(f"pulls?state=open&head={owner}:{BOT_BRANCH}", token, repo=repo)
    body = (f"{summary}\n\nAutomated by `.github/scripts/security_validation_nightly.py` "
            f"(tracking issue #{issue}). Review the rows, then merge; the next run "
            f"force-pushes this branch if it changes again.")
    if existing:
        github(f"pulls/{existing[0]['number']}", token, "PATCH",
               {"title": f"[#{issue}] Security validation: nightly maintenance {today}", "body": body}, repo)
        return existing[0]["html_url"]
    pr = github("pulls", token, "POST", {
        "title": f"[#{issue}] Security validation: nightly maintenance {today}",
        "head": BOT_BRANCH, "base": "master", "body": body}, repo)
    return pr["html_url"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
    ap.add_argument("--check", action="store_true", help="report only; exit 1 if anything would change")
    ap.add_argument("--github", action="store_true",
                    help="commit, open/update the bot pull request and comment on the tracking issue")
    ap.add_argument("--since", help="log merged pull requests from this date (YYYY-MM-DD); "
                                    "default: the newest log entry, or %d days" % FIRST_RUN_DAYS)
    ap.add_argument("--assignee", default="bdotan1976", help="assignee of the tracking issue")
    args = ap.parse_args()
    root = os.path.abspath(args.root)
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN")
    if (args.github or token) and not repo:
        print("GITHUB_REPOSITORY is not set; --github and GITHUB_TOKEN-backed runs need the "
              "owner/name of the repository")
        return 1
    if args.github and os.environ.get(ARM_VAR) != "1":
        print(f"{ARM_VAR} is not '1': this repository does not run the nightly maintenance; nothing done")
        return 0

    before = {p: plan_check.read(os.path.join(root, p)) if os.path.isfile(os.path.join(root, p)) else ""
              for p in (plan_check.PLAN, LOG)}
    if args.check:
        fixes, remaining = [], plan_check.check_plan(root)
    else:
        fixes, remaining = repair_plan(root)

    rows = []
    if token:
        _, _, last = read_log(root)
        since = (datetime.datetime.strptime(args.since, "%Y-%m-%d") if args.since else
                 last or datetime.datetime.utcnow() - datetime.timedelta(days=FIRST_RUN_DAYS))
        prs = merged_prs(repo, token, since)
        if args.check:
            _, logged, _ = read_log(root)
            ids = plan_ids(root)
            rows = [(pr, coverage_of(pr, ids)[1]) for pr in prs
                    if pr["number"] not in logged and relevant_files(pr)]
        else:
            rows = update_log(root, prs)
    else:
        print("note: GITHUB_TOKEN not set, the traceability log is not updated")

    untraced = [pr for pr, is_untraced in rows if is_untraced]
    lines = []
    if fixes:
        lines.append("Repaired in the plan:\n" + "\n".join(f"- {f}" for f in fixes))
    if rows:
        lines.append(f"Logged {len(rows)} merged pull request(s) touching security-relevant paths"
                     + (f", {len(untraced)} untraced: " + ", ".join(f"#{p['number']}" for p in untraced)
                        if untraced else "") + ".")
    if remaining:
        lines.append("Needs a person (not repaired):\n" + "\n".join(f"- {p}" for p in remaining))
    summary = "\n\n".join(lines) or "Plan and log are up to date."
    print(summary)

    changed = any(plan_check.read(os.path.join(root, p)) != before[p] for p in before
                  if os.path.isfile(os.path.join(root, p))) or (not before[LOG] and rows)
    if args.check:
        return 1 if (fixes or rows or remaining) else 0

    if args.github and token:
        issue = tracking_issue(repo, token, args.assignee)
        if changed:
            url = open_or_update_pr(root, repo, token, issue, summary)
            print(f"pull request: {url}")
        if remaining or untraced:
            if summary == last_bot_report(repo, token, issue):
                print(f"issue #{issue}: unchanged since the last report, no new comment")
            else:
                github(f"issues/{issue}/comments", token, "POST",
                       {"body": f"Nightly run {datetime.date.today().isoformat()}:\n\n{summary}"}, repo)
                print(f"reported on issue #{issue}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
