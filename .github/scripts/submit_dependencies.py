#!/usr/bin/env python3
# ==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

"""Report the pinned third-party dependencies to GitHub's dependency graph.

GitHub only discovers dependencies from manifests it can parse (here
requirements.txt). The C/C++ dependencies vtune-lite builds or ships come
through CMake and are pinned in cmake/ThirdPartyVersions.cmake, so they are
invisible to the dependency graph, to Dependabot alerts and to the repository's
SBOM export unless they are submitted explicitly. This script reads that one
file -- the single source of truth for the pins -- and

  --check            verifies every pin has a package mapping (presubmit)
  --snapshot FILE    writes a dependency-submission snapshot
  --spdx FILE        writes an SPDX 2.3 document of the same packages
  --submit           POSTs the snapshot to the dependency-submission API
                     (needs GITHUB_TOKEN with contents:write, GITHUB_REPOSITORY,
                     GITHUB_SHA, GITHUB_REF)

Adding a dependency: add its pin to cmake/ThirdPartyVersions.cmake as today
and one entry to PACKAGES below; --check fails until both exist.
"""

import argparse
import datetime
import json
import os
import re
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # .github/scripts -> repo
PINS = os.path.join(ROOT, "cmake", "ThirdPartyVersions.cmake")
MANIFEST = "cmake/ThirdPartyVersions.cmake"

# pin variable -> (package name, purl namespace/name, license, how it is used, requirements.txt-style scope)
# "version" pins (tags) are reported as the version; commit pins as the version with the commit in the purl.
PACKAGES = {
    "LEVEL_ZERO_COMMIT_ID":    ("level-zero",       "github/oneapi-src/level-zero",            "MIT",          "headers"),
    "IGA_COMMIT_ID":           ("intel-graphics-compiler", "github/intel/intel-graphics-compiler", "MIT",      "headers"),
    "COMPUTE_RUNTIME_COMMIT":  ("compute-runtime",  "github/intel/compute-runtime",            "MIT",          "headers"),
    "OPENCL_HEADERS_COMMIT":   ("OpenCL-Headers",   "github/KhronosGroup/OpenCL-Headers",      "Apache-2.0",   "headers"),
    "ITT_HASH":                ("ittapi",           "github/intel/ittapi",                     "BSD-3-Clause", "static library"),
    "PERFETTO_TAG":            ("perfetto",         "github/google/perfetto",                  "Apache-2.0",   "trace protos"),
    "PROTOBUF_COMMIT":         ("protobuf",         "github/protocolbuffers/protobuf",         "BSD-3-Clause", "static library"),
    "ABSEIL_COMMIT":           ("abseil-cpp",       "github/abseil/abseil-cpp",                "Apache-2.0",   "static library"),
}
# Pins that are not packages (checksums, minimum installed versions, paired tags).
NOT_PACKAGES = {
    "VTUNE_LITE_MIN_LEVEL_ZERO_VERSION", "VTUNE_LITE_MIN_IGC_VERSION", "VTUNE_LITE_MIN_OPENCL_VERSION",
    "VTUNE_LITE_MIN_PROTOBUF_VERSION", "PERFETTO_SRC_SHA256", "PERFETTO_PROTO_SHA256",
    "PROTOBUF_TAG", "ABSEIL_TAG",
}
# A tag paired with a commit pin: reported as the human-readable version.
TAG_FOR = {"PROTOBUF_COMMIT": "PROTOBUF_TAG", "ABSEIL_COMMIT": "ABSEIL_TAG"}

SET_RE = re.compile(r'^\s*set\(\s*([A-Z0-9_]+)\s+"?([^"\s)]+)"?', re.MULTILINE)


def read_pins():
    text = open(PINS, encoding="utf-8").read()
    pins = {}
    for name, value in SET_RE.findall(text):
        pins.setdefault(name, value)  # first definition wins (the FORCE override repeats a value)
    return pins


def check(pins):
    problems = []
    for name in pins:
        if name not in PACKAGES and name not in NOT_PACKAGES:
            problems.append(f"{MANIFEST}: pin {name} has no entry in PACKAGES or NOT_PACKAGES of {os.path.relpath(__file__, ROOT)}")
    for name in PACKAGES:
        if name not in pins:
            problems.append(f"{MANIFEST}: PACKAGES expects pin {name}, which is not defined")
    return problems


# Components without a pin of their own because they ship inside another pinned
# source tree: (name, purl namespace/name#subpath, license, use, pin they follow).
BUNDLED = [
    ("utf8_range", "github/protocolbuffers/protobuf#third_party/utf8_range", "MIT", "static library (bundled with protobuf)", "PROTOBUF_COMMIT"),
]


def packages(pins):
    out = []
    for pin, (name, purl_base, license_id, use) in PACKAGES.items():
        value = pins[pin]
        is_commit = re.fullmatch(r"[0-9a-f]{40}", value) is not None
        tag = pins.get(TAG_FOR.get(pin, ""), None)
        version = tag or value
        purl = f"pkg:{purl_base}@{value}"
        out.append({"pin": pin, "name": name, "version": version, "commit": value if is_commit else None,
                    "purl": purl, "license": license_id, "use": use})
    for name, purl_base, license_id, use, pin in BUNDLED:
        value = pins[pin]
        base, _, subpath = purl_base.partition("#")
        out.append({"pin": pin, "name": name, "version": pins.get(TAG_FOR.get(pin, ""), value), "commit": value,
                    "purl": f"pkg:{base}@{value}#{subpath}", "license": license_id, "use": use})
    return out


def snapshot(pkgs, repo, sha, ref, run_id):
    resolved = {}
    for p in pkgs:
        resolved[p["purl"]] = {"package_url": p["purl"], "relationship": "direct", "scope": "runtime",
                               "dependencies": []}
    return {
        "version": 0,
        "sha": sha,
        "ref": ref,
        "job": {"correlator": "vtune-lite-third-party", "id": str(run_id)},
        "detector": {"name": "vtune-lite-third-party", "version": "1",
                     "url": f"https://github.com/{repo}/blob/master/.github/scripts/submit_dependencies.py"},
        "scanned": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "manifests": {MANIFEST: {"name": MANIFEST, "file": {"source_location": MANIFEST}, "resolved": resolved}},
    }


def spdx(pkgs, repo, sha):
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    root_id = "SPDXRef-vtune-lite"
    doc = {
        "spdxVersion": "SPDX-2.3", "dataLicense": "CC0-1.0", "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"vtune-lite third-party components ({sha[:12]})",
        "documentNamespace": f"https://github.com/{repo}/sbom/{sha}",
        "creationInfo": {"created": now, "creators": ["Tool: vtune-lite-submit_dependencies-1"]},
        "packages": [{"SPDXID": root_id, "name": "vtune-lite", "versionInfo": sha, "downloadLocation": f"https://github.com/{repo}",
                      "filesAnalyzed": False, "licenseConcluded": "MIT", "licenseDeclared": "MIT",
                      "externalRefs": [{"referenceCategory": "PACKAGE-MANAGER", "referenceType": "purl",
                                        "referenceLocator": f"pkg:github/{repo}@{sha}"}]}],
        "relationships": [{"spdxElementId": "SPDXRef-DOCUMENT", "relationshipType": "DESCRIBES", "relatedSpdxElement": root_id}],
    }
    for p in pkgs:
        pid = "SPDXRef-" + re.sub(r"[^A-Za-z0-9.-]", "-", p["name"])
        doc["packages"].append({
            "SPDXID": pid, "name": p["name"], "versionInfo": p["version"],
            "downloadLocation": "https://" + p["purl"][len("pkg:"):].split("@")[0].replace("github/", "github.com/", 1),  # repository of the pinned source
            "filesAnalyzed": False, "licenseConcluded": p["license"], "licenseDeclared": p["license"],
            "comment": f"{p['use']}; pinned in {MANIFEST}" + (f" (commit {p['commit']})" if p["commit"] else ""),
            "externalRefs": [{"referenceCategory": "PACKAGE-MANAGER", "referenceType": "purl", "referenceLocator": p["purl"]}],
        })
        doc["relationships"].append({"spdxElementId": root_id, "relationshipType": "DEPENDS_ON", "relatedSpdxElement": pid})
    return doc


def submit(snap, repo, token):
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/dependency-graph/snapshots",
                                 data=json.dumps(snap).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                          "Content-Type": "application/json", "X-GitHub-Api-Version": "2022-11-28"})
    # The URL is a fixed https://api.github.com endpoint built above, not user input.
    with urllib.request.urlopen(req, timeout=60) as r:  # nosec B310
        body = json.load(r)
    print(f"submitted snapshot {body.get('id')}: {body.get('result')} -- {body.get('message')}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--snapshot", metavar="FILE")
    ap.add_argument("--spdx", metavar="FILE")
    ap.add_argument("--submit", action="store_true")
    a = ap.parse_args()

    pins = read_pins()
    problems = check(pins)
    for x in problems:
        print(f"::error::{x}")
    if problems:
        return 1
    if a.check and not (a.snapshot or a.spdx or a.submit):
        print(f"third-party pins: OK ({len(PACKAGES)} packages)")
        return 0

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not repo:
        print("GITHUB_REPOSITORY is not set; the snapshot needs the owner/name of the repository", file=sys.stderr)
        return 1
    sha = os.environ.get("GITHUB_SHA", "0" * 40)
    ref = os.environ.get("GITHUB_REF", "refs/heads/master")
    run_id = os.environ.get("GITHUB_RUN_ID", "local")
    pkgs = packages(pins)
    snap = snapshot(pkgs, repo, sha, ref, run_id)
    if a.snapshot:
        json.dump(snap, open(a.snapshot, "w"), indent=2)
        print(f"wrote {a.snapshot}")
    if a.spdx:
        json.dump(spdx(pkgs, repo, sha), open(a.spdx, "w"), indent=2)
        print(f"wrote {a.spdx}")
    if a.submit:
        token = os.environ.get("GITHUB_TOKEN")
        if not token:
            print("::error::GITHUB_TOKEN is required for --submit")
            return 1
        submit(snap, repo, token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
