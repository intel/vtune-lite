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

## License

Intel® VTune™ Lite is licensed under the terms in [LICENSE](LICENSE). By contributing to the project, you agree to the license and copyright terms therein and release your contribution under these terms.

## Sign your work

Please use the sign-off line at the end of the patch. Your signature certifies that you wrote the patch or otherwise have the right to pass it on as an open source patch. The rules are pretty simple: if you can certify
the below (from [developercertificate.org](http://developercertificate.org/)):

```
Developer Certificate of Origin
Version 1.1

Copyright (C) 2004, 2006 The Linux Foundation and its contributors.
660 York Street, Suite 102,
San Francisco, CA 94110 USA

Everyone is permitted to copy and distribute verbatim copies of this
license document, but changing it is not allowed.

Developer's Certificate of Origin 1.1

By making a contribution to this project, I certify that:

(a) The contribution was created in whole or in part by me and I
    have the right to submit it under the open source license
    indicated in the file; or

(b) The contribution is based upon previous work that, to the best
    of my knowledge, is covered under an appropriate open source
    license and I have the right under that license to submit that
    work with modifications, whether created in whole or in part
    by me, under the same open source license (unless I am
    permitted to submit under a different license), as indicated
    in the file; or

(c) The contribution was provided directly to me by some other
    person who certified (a), (b) or (c) and I have not modified
    it.

(d) I understand and agree that this project and the contribution
    are public and that a record of the contribution (including all
    personal information I submit with it, including my sign-off) is
    maintained indefinitely and may be redistributed consistent with
    this project or the open source license(s) involved.
```

Then you just add a line to every git commit message saying:

    Signed-off-by: Joe Smith <joe.smith@email.com>

Using your known identity (sorry, no anonymous contributions.)

If you set your `user.name` and `user.email` git configs, you can sign your
commit automatically with `git commit -s`.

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

* The default branch is the only long-lived branch and is always releasable. Every
  change arrives through a pull request with at least one approving review,
  a `Signed-off-by` line and green pre-submit checks (build and tests on
  Linux and Windows, security validation plan check, secrets scan). Force
  pushes to and deletion of the default branch are disabled.
* Work happens on short-lived topic branches that are deleted after the
  merge.
* Releases are tagged on the default branch as
  `vtune-lite-v<major>.<minor>.<patch>`. A tag is only placed on a
  commit whose scheduled scans (static analysis, binary composition scan,
  dependency graph) are clean and whose release checklist in
  `doc/security_validation_plan.md` has been walked.
* Binaries are distributed and signed through the product's release channel,
  not as repository release assets; the repository publishes source only.
* Third-party GitHub Actions are pinned by commit SHA, with the version in a
  comment, and are updated by hand.
