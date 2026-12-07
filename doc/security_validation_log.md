# Security validation log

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
| 2026-11-17 | #94 [UNITRACE-0] Test that the installed README.md is the one prepared for the release | @bdotan1976 | `.github/workflows/build_and_test.yml` | **untraced** |
| 2026-11-17 | #93 [UNITRACEI-297] Declare all special member functions where one is user-defined | @bdotan1976 | `src/levelzero/ze_collector.h`, `src/utils/kernel_disassembler.h`, `src/utils/logger_factory.h` | **untraced** |
| 2026-11-17 | #92 [UNITRACEI-297] Use the iterator returned by insert() for new timestamp caches | @bdotan1976 | `src/chromelogger.h` | **untraced** |
| 2026-11-17 | #91 [UNITRACEI-297] Protect the ITT event names against concurrent creation | @bdotan1976 | `src/itt/itt_collector.h` | **untraced** |
| 2026-11-17 | #90 [UNITRACEI-297] Read the command list's in-order flag before releasing the lock | @bdotan1976 | `src/levelzero/ze_collector.h` | **untraced** |
| 2026-11-17 | #89 [UNITRACEI-297] Keep the collector options out of a type-punning union | @bdotan1976 | `src/collector_options.h` | **untraced** |
| 2026-11-17 | #88 [UNITRACEI-262] Spell the product name Intel® VTune™ Lite in the documentation | @bdotan1976 | `doc/secure_deployment.md`, `doc/vulnerability_handling.md` | **untraced** |
| 2026-11-17 | #78 [UNITRACEI-294] Fix for incorrect work-group size for OpenMP workloads. | @Sarbojit2019 | `src/levelzero/ze_collector.h` | **untraced** |
| 2026-11-17 | #70 [UNITRACEI-169] Add --capture-source to keep the profiled kernel sources | @halon95 | `doc/input_validation_and_error_handling.md`, `src/levelzero/ze_metrics.h`, `src/utils/logger_factory.cc`, `src/utils/logger_factory.h` (+2) | **untraced** |
| 2026-11-17 | #69 [UNITRACE-0] chore: prepare for public release | @bdotan1976 | `test/test_dashboard_bridge.py` | plan |
| 2026-11-16 | #83 [UNITRACEI-296] OpenCL: drop the trailing NULs of the device name | @bdotan1976 | `src/opencl/cl_collector.h` | **untraced** |
| 2026-11-16 | #82 [UNITRACEI-296] Stall sampling: size the sample IP by the device IP version | @bdotan1976 | `src/levelzero/ze_collector.h`, `src/levelzero/ze_metrics.h` | **untraced** |
| 2026-11-16 | #81 [#0] Bump the github-actions group across 1 directory with 4 updates | @dependabot[bot] | `.github/workflows/build_and_test.yml`, `.github/workflows/dependency_submission.yml` | **untraced** |
| 2026-11-16 | #80 [UNITRACEI-296] Tell the user when metric data post-processing is in progress | @bdotan1976 | `src/levelzero/ze_collector.h`, `src/levelzero/ze_metrics.h` | **untraced** |
| 2026-11-16 | #74 [UNITRACEI-285] Reset the graph capture flags of a released command list under graphs_mutex_ | @bdotan1976 | `src/levelzero/ze_collector.h` | **untraced** |
| 2026-11-15 | #41 [UNITRACEI-271] do not trace the collector's own API calls during FlushData() | @ylachman | `scripts/gen_tracing_callbacks.py`, `src/levelzero/ze_collector.h`, `src/opencl/cl_collector.h`, `src/unicontrol.h` | plan |
| 2026-11-12 | #72 [UNITRACEI-283] Kernel disassembler: map the second Xe3p core family (0x2301) to IGA_XE3P_XPC | @bdotan1976 | `src/utils/kernel_disassembler.h` | **untraced** |
| 2026-11-11 | #62 [UNITRACEI-258] Put --result-dir output of each compute node in a <hostname> subfolder | @ElroiIzaks | `.github/workflows/build_and_test.yml`, `src/utils/logger_factory.cc`, `src/utils/logger_factory.h`, `src/utils/utils_host.h` | **untraced** |
| 2026-11-10 | #33 [UNITRACEI-277] Handle zeEventCounterBasedCreate | @gzadica1 | `scripts/gen_tracing_callbacks.py`, `src/levelzero/ze_collector.h` | **untraced** |
| 2026-11-10 | #20 [UNITRACEI-0] vtune-lite test keeps asm output outside of test/output. | @Sarbojit2019 | `.github/workflows/build_and_test.yml`, `src/utils/logger_factory.cc`, `src/utils/logger_factory.h` | **untraced** |
| 2026-11-09 | #61 [UNITRACEI-285] Fix the Coverity findings in the launcher and loggers | @bdotan1976 | `src/chromelogger.h`, `src/levelzero/ze_collector.h`, `src/tracer.h` | **untraced** |
| 2026-11-08 | #45 [UNITRACEI-262] Spell the product name VTune Lite in prose | @bdotan1976 | `doc/secure_deployment.md`, `doc/vulnerability_handling.md` | none - product name capitalization in prose only |
| 2026-11-08 | #44 [UNITRACEI-216] Add the publication year to the Intel copyright notices | @bdotan1976 | `.github/scripts/check_hardening.sh`, `.github/scripts/check_security_validation_plan.py`, `.github/scripts/security_validation_nightly.py`, `.github/scripts/submit_dependencies.py` (+51) | none - copyright year added to the notices, no code change |
| 2026-11-08 | #40 [UNITRACEI-282] Pin GitHub Actions by SHA, add Dependabot, document the branch and release model | @bdotan1976 | `.github/scripts/security_validation_nightly.py`, `.github/scripts/submit_dependencies.py`, `.github/workflows/build_and_test.yml`, `.github/workflows/dependency_submission.yml` | none - CI hygiene (action pinning, Dependabot) and contributor documentation; no change to a test or requirement |
| 2026-11-08 | #13 [UNITRACEI-203] Change trace metrics link format | @halon95 | `scripts/metrics/analyzeperfmetrics.py`, `scripts/metrics/perfdashboard.py`, `src/chromelogger.h`, `src/levelzero/ze_collector.h` (+2) | **untraced** |
| 2026-11-05 | #39 [UNITRACEI-136] Value-initialize the kernel timestamp result in ProcessCommandSubmitted | @bdotan1976 | `src/levelzero/ze_collector.h` | SV-35 |
| 2026-11-05 | #38 [UNITRACEI-281] Document the vulnerability handling process | @bdotan1976 | `.github/scripts/check_security_validation_plan.py`, `doc/vulnerability_handling.md` | plan |
| 2026-11-05 | #37 [UNITRACEI-132] Use American spelling in the security documents | @bdotan1976 | `doc/input_validation_and_error_handling.md` | plan |
| 2026-11-05 | #36 [UNITRACEI-136] Value-initialize the last five records Coverity flags as copied uninitialized | @bdotan1976 | `src/levelzero/ze_collector.h`, `src/omp/ompt_collector.h` | SV-35 |
| 2026-11-05 | #34 [UNITRACEI-136] Fix the defects from the first Coverity snapshot and add plan row SV-35 | @bdotan1976 | `.github/scripts/check_security_validation_plan.py`, `src/itt/itt_collector.h`, `src/levelzero/ze_collector.h`, `src/omp/ompt_collector.h` (+1) | plan |
| 2026-11-05 | #32 [UNITRACEI-280] Nightly security-validation maintenance instead of a per-PR gate; CI scripts under .github/scripts | @bdotan1976 | `.github/scripts/check_hardening.sh`, `.github/scripts/check_security_validation_plan.py`, `scripts/check_security_validation_plan.py`, `.github/scripts/security_validation_nightly.py` (+7) | plan |
| 2026-11-05 | #26 [UNITRACEI-268] Fix collector ownership leaks exposed by sanitizer testing | @bdotan1976 | `src/chromelogger.h`, `src/levelzero/ze_collector.h`, `src/levelzero/ze_metrics.h` | plan |
| 2026-11-05 | #24 [UNITRACEI-257, UNITRACEI-248] Use protobuf output format by default. | @gzadica1 | `src/tracer.cc`, `src/utils/logger_factory.h`, `src/vtune_lite.cc` | SV-01 |
| 2026-11-05 | #22 [UNITRACEI-268] Add runtime security regression tests; refuse untrusted symbolic links in logger output paths | @bdotan1976 | `.github/workflows/build_and_test.yml`, `doc/secure_deployment.md`, `scripts/check_security_validation_plan.py`, `src/utils/logger_factory.cc` (+8) | plan |
| 2026-11-04 | #30 [UNITRACEI-276] Report the pinned third-party dependencies to the dependency graph | @bdotan1976 | `.github/workflows/dependency_submission.yml`, `scripts/check_security_validation_plan.py`, `scripts/submit_dependencies.py` | plan |
| 2026-11-04 | #25 [UNITRACEI-275] Resolve the XPTI dispatcher at run time instead of linking libxptifw | @bdotan1976 | `src/vtune_lite.cc`, `src/xpti/xpti_collector.h` | SV-13 |
| 2026-11-04 | #21 [UNITRACEI-273] Avoid a collector self-deadlock on a thread's first event destroy/reset | @bdotan1976 | `src/levelzero/ze_collector.h` | plan |
| 2026-11-04 | #19 [UNITRACEI-156] Quote command-line arguments passed to CreateProcess | @bdotan1976 | `src/vtune_lite.cc` | plan |
| 2026-11-04 | #18 [UNITRACEI-268] Add the security validation plan and a presubmit check for it | @bdotan1976 | `scripts/check_security_validation_plan.py` | plan |
| 2026-11-04 | #16 [UNITRACEI-266] Document secure deployment; owner-only session control channel | @bdotan1976 | `doc/secure_deployment.md`, `src/unicontrol.h`, `src/utils/shared_memory.h`, `src/vtune_lite.cc` | **untraced** |
| 2026-11-03 | #17 [UNITRACEI-267] Document input validation and error handling | @bdotan1976 | `doc/input_validation_and_error_handling.md`, `doc/secure_deployment.md`, `src/tracer.cc`, `src/utils/shared_memory.h` (+1) | **untraced** |
| 2026-11-03 | #15 [UNITRACEI-265] Run Bandit on the Python code in CI | @bdotan1976 | `.github/workflows/build_and_test.yml`, `bandit.yaml`, `scripts/metrics/perfdashboard.py` | **untraced** |
| 2026-11-03 | #12 [UNITRACEI-263] Build with standard compiler hardening flags | @bdotan1976 | `.github/workflows/build_and_test.yml`, `cmake/Hardening.cmake` | **untraced** |
| 2026-11-02 | #11 [UNITRACEI-151] Protect Windows library loading against DLL injection | @bdotan1976 | `src/utils/library_loader.h`, `src/vtune_lite.cc` | **untraced** |
| 2026-11-02 | #10 Remove internal references from comments and docs (public mirror prep) | @bdotan1976 | `src/chromelogger.h`, `src/levelzero/ze_event_cache.h`, `src/utils/shared_memory.h` | **untraced** |
| 2026-11-02 | #9 CI: cache third-party content | @bdotan1976 | `.github/workflows/build_and_test.yml` | **untraced** |
| 2026-11-02 | #8 Use installed headers and allow builds without network fetch | @bdotan1976 | `cmake/ThirdPartyVersions.cmake`, `scripts/build_utils.py`, `scripts/gen_l0_loader.py`, `scripts/gen_tracing_callbacks.py` (+8) | **untraced** |
| 2026-11-02 | #5 [UNITRACEI-155] Harden the Windows private temporary data folder (SDL330) | @bdotan1976 | `src/vtune_lite.cc` | **untraced** |
| 2026-11-02 | #4 [UNITRACEI-155] Restrict output permissions and validate path components (SDL330) | @bdotan1976 | `src/levelzero/ze_metrics.h`, `src/utils/logger_factory.cc`, `src/utils/logger_factory.h` | **untraced** |
| 2026-11-02 | #3 [UNITRACEI-213] Build protobuf v31.1 with Abseil 20250512.1 (Perfetto's pair) | @bdotan1976 | `scripts/get_protobuf.py`, `src/perfettologger.h` | **untraced** |
| 2026-11-01 | #2 Rename unitrace to vtune-lite | @bdotan1976 | `.github/workflows/build_and_test.yml`, `scripts/gen_tracing_callbacks.py`, `scripts/gen_tracing_common_header.py`, `scripts/get_commit_hash.py` (+44) | **untraced** |
| 2026-10-31 | #1 Move unitrace into this repo, with history and CI | @bdotan1976 | `.github/workflows/build_and_test.yml`, `scripts/build_utils.py`, `scripts/convert_dll_to_lib.py`, `scripts/gen_l0_loader.py` (+59) | **untraced** |
