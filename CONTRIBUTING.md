<!--
*******************************************************************************
* MIT License
*
* Copyright (C) 2026 Intel Corporation
*
* Permission is hereby granted, free of charge, to any person obtaining a copy
* of this software and associated documentation files (the "Software"), to deal
* in the Software without restriction, including without limitation the rights
* to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
* copies of the Software, and to permit persons to whom the Software is
* furnished to do so, subject to the following conditions:

* The above copyright notice and this permission notice shall be included in all
* copies or substantial portions of the Software.

* THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
* IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
* FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
* AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
* LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
* OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
* SOFTWARE.
******************************************************************************/-->

## How to Contribute 

At this stage we do not accept external pull requests. We will change this soon.

For now, please submit issues or start a discussion.

## Developer Certificate of Origin

Every commit must carry a `Signed-off-by` line certifying the
[Developer Certificate of Origin](https://developercertificate.org/). Add it with
`git commit -s`.

The pull request title must start with the related Jira ticket(s) or GitHub issue
number(s) in square brackets, followed by a short description of the change:

```
[<Jira ticket or #issue number>] <short description of the change>
```

Several tickets can be listed, separated by commas:

```
[ABC-123, ABC-124] <short description of the change>
```

Pull requests that only touch documentation, security/SDL documents, bot
workflows or repository metadata (see the `changes` job in
`.github/workflows/build_and_test.yml`) skip the build-and-test matrix; the
`Build needed?` check still reports success so the pull request can be merged.

See the README for how to build and run the tests. 
## Branches, tags and releases

* `master` is the only long-lived branch and is always releasable. Every
  change arrives through a pull request with at least one approving review,
  a `Signed-off-by` line and green pre-submit checks (build and tests on
  Linux and Windows, security validation plan check, secrets scan). Force
  pushes to and deletion of `master` are disabled.
* Work happens on short-lived topic branches that are deleted after the
  merge.
* Releases are tagged on `master` as `vtune-lite-v<major>.<minor>.<patch>`
  (older history keeps the `unitrace-v*` tags). A tag is only placed on a
  commit whose scheduled scans (static analysis, binary composition scan,
  dependency graph) are clean and whose release checklist in
  `doc/security_validation_plan.md` has been walked.
* Binaries are distributed and signed through the product's release channel,
  not as repository release assets; the repository publishes source only.
* Third-party GitHub Actions are pinned by commit SHA, with the version in a
  comment. Dependabot proposes the updates on demand (Insights -> Dependency
  graph -> Dependabot -> "Check for updates"), one grouped PR per ecosystem;
  it does not run on a schedule.
