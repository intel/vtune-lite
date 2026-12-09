# Security and privacy validation plan

This plan states what is validated about vtune-lite's security properties, how,
and by which test, so that every security objective and every documented
control can be traced to a check with a pass/fail criterion. It complements
`doc/secure_deployment.md` (the properties and defaults the tool promises) and
`doc/input_validation_and_error_handling.md` (where untrusted data enters and
how it is validated). Test identifiers below (`SV-nn`) are referenced from pull
requests and release checklists.

## 1. Scope

**In scope**

* The launcher (`vtune-lite`), the collector library loaded into the profiled
  application (`libvtune_lite_tool.so` / `vtune_lite_tool.dll`), the MPI helper
  library, and the analysis scripts under `scripts/`.
* Every interface listed in the external-interfaces table of
  `doc/input_validation_and_error_handling.md`: command line, environment
  variables, metric configuration files, kernel filter lists, the target's
  binaries and modules, target-provided names, the session control shared
  memory, the tool's intermediate files, and the trace/metric files the scripts
  consume.
* The security-relevant defaults and settings in `doc/secure_deployment.md`:
  output file permissions, the private data directory, session control,
  collector loading, metric collection enablement, the dashboard/metrics server
  bind address.
* The agent skill under `skills/` (text only): the commands it tells an agent
  to run and the result data it tells the agent to read.
* Build-time controls: compiler hardening flags, dependency pinning, static
  analysis of the Python code.
* Linux (Ubuntu 24.04 on the CI runners and lab machines) and Windows.

**Out of scope**

* The GPU driver, Level Zero / OpenCL runtimes, oneAPI compilers and the
  operating system: trusted platform components (see trust assumptions).
* The correctness of the profiled application.
* The AI agent client, its approval prompt and the model provider:
  user-chosen third-party software (see trust assumptions).
* Performance validation (covered by the functional test suite and the
  profiling-overhead measurements done per change).
* Privacy: vtune-lite processes no personal data. The only person-related
  values it handles are the invoking user's identity (uid / user name, used to
  scope file ownership and the per-user control channel) and whatever the
  profiled application puts into kernel names, which are written to the user's
  own trace files. vtune-lite itself sends no data off the host; an agent
  following the agent skill may send result data to its model provider (see
  `doc/secure_deployment.md`, "Agent skill"). Privacy validation of
  vtune-lite itself is therefore limited to SV-07/SV-08 (output stays
  owner-only) and SV-30 (no network listener beyond localhost).

## 2. Trust assumptions

| Trusted | Not trusted |
|---|---|
| The invoking user, and the operating system account the tool runs under | The profiled application: its binaries, kernel names, environment changes, forks, and anything it writes to the private data directory |
| The GPU driver and runtimes, the compilers, the OS kernel and libc | Other local users: anything they can pre-create or alter in shared locations (`/dev/shm`, `%TEMP%`, `/tmp`), including name squatting |
| The installed vtune-lite binaries and their installation directory | Input files the user points the tool at (metric configuration, filter files, traces given to the scripts): parsed defensively, never trusted for structure |
| Files the tool itself wrote into its private, owner-only data directory (parsed robustly, not strictly) | Network peers of the dashboard/metrics server (bound to localhost; still treated as untrusted input) |
| The AI agent client, acting as the user, and its approval prompt for the commands the agent runs | Result text an agent reads (kernel names, paths, host name): a model may follow instructions embedded in it |

A consequence recorded in `doc/secure_deployment.md`: the launcher and the
profiled application must run as the same user. A target that changes identity
is outside the control channel's design.

## 3. Inputs reviewed

* The security objectives and controls described in `doc/secure_deployment.md`
  and `doc/input_validation_and_error_handling.md`.
* The security requirements assigned to the project (input validation, error
  handling, least-privilege permissions, temporary-file handling, library
  loading on Windows, compiler hardening, secure defaults and configuration
  guidance, Python static analysis, fuzz testing) -- each mapped in section 5.
* Code review findings on the security pull requests (file permission
  inheritance, shared-memory ownership, injection failure exit status, race on
  segment creation), each of which produced a test below.
* Previous validation: the fuzzing campaigns under `test/fuzz/`, the functional
  suite in `test/tests.txt`, and the session-control scenario runs on Linux
  and Windows GPU lab machines whose results are recorded on the pull requests.
* No threat-model or secure-design-review deliverable exists for this project;
  the threat list in section 5 is derived from the trust assumptions above.

## 4. Methodologies and tools

| Method | What it covers | Where it runs |
|---|---|---|
| Negative / boundary tests on parsers | Command line, environment numbers, filter syntax, metric configuration | `cpp_test/metric_config`, `print_options_schema`, fuzz corpora replay (`test/fuzz/regression`) in CI |
| Coverage-guided fuzzing (libFuzzer, atheris) | Every parser of untrusted input, JSON writers | `test/fuzz/run_fuzz.sh` campaigns per release; crash-free replay of all reproducers in CI |
| Permission and ownership checks | Output files, private data directory, shared memory | `test/security_runtime_test.py` (Linux output modes/ownership and Windows temporary-folder ACLs), `shared_memory` unit test (Linux); remaining session scenarios on the release checklist |
| Runtime negative tests | Logger output symlinks, Windows DLL search and injection-failure cleanup | `test/security_runtime_test.py` in the applicable Linux/Windows CI job |
| Listener inspection | Dashboard and metrics-server bind addresses | Real socket binding checks in `test/test_dashboard_bridge.py` (Linux CI) |
| Adversarial local-user scenarios | Name squatting in `/dev/shm`, stale world-accessible segments, fork after stop, nested launcher, orphan sweep, lock hold | `test/security/session_control_linux.sh` (second local user) and `session_control_windows.ps1` on GPU machines, per release |
| Binary inspection | Hardening flags present in every shipped binary | `.github/scripts/check_hardening.sh` (Linux), `dumpbin /headers` (Windows) in CI |
| Static analysis | Python scripts | Bandit in CI (`bandit.yaml`) |
| Functional regression | No security change breaks collection; signal handling and session stop flush data | `test/tests.txt` on PVC, BMG and Windows runners |
| Manual review | Items without an automated check yet (marked M below) | Per pull request touching the control; release checklist |

Pass/fail: an automated test passes when the CI step is green; a manual check
passes when the reviewer records the observed value in the pull request. Any
failure blocks the merge or the release.

This plan is kept in line with the tree by the `Security validation nightly`
workflow (`.github/scripts/security_validation_nightly.py`, on top of
`.github/scripts/check_security_validation_plan.py`): every automated test row
must name an existing `test/tests.txt` section, `test/cpp_test` directory or CI
step, and every `SV` id used must have a row. A renamed test is re-pointed by
the nightly run itself, as a pull request whose description names each
`old -> new` change: the heuristic is a unique close name match, so a deleted
test with one similar sibling would be re-pointed too, and the reviewer of
that pull request is the guard. Anything else is reported on the tracking
issue. Pull requests are not gated: a change to a security-relevant path may
still state which tests cover it (`Security validation: SV-nn, ...` or
`Security validation: none - <reason>`), and every such merge is recorded in
`doc/security_validation_log.md` for the per-release security validation
review. Locally: `python3 .github/scripts/check_security_validation_plan.py`.

## 5. Traceability: objective → threat → control → test

| Objective | Threat | Control (code) | Tests |
|---|---|---|---|
| **O1** Malformed input cannot crash or subvert the tool | Crafted command line, env values, config/filter files, target binaries, intermediate files, traces | Strict numeric parsing (`ToInt`/`ToUint32`, `ParseDeviceIndex`, ...), strict `config_node.h` parser + validator, bounds-checked `elf64_reader.h`, robust record readers, JSON escaping | SV-01..SV-06, SV-20 |
| **O2** Output is readable only by the invoking user | Other local users read traces/metrics; a world-readable directory left behind | `0700` dirs / `0600` files on Linux; random-name owner-only temp folder on Windows; `umask` guidance | SV-07, SV-08, SV-09 |
| **O3** A target cannot steer output or escape the data directory | Crafted application name / rank in output paths; symlinks | `SanitizePathComponent()`; symlink refusal in Linux logger paths | SV-10, SV-11 |
| **O2** Output is readable only by the invoking user, apart from trusted system administrators | Other local users read traces/metrics; a world-readable directory left behind | `0700` dirs / `0600` files on Linux; random-name Windows temp folder with a user/SYSTEM/Administrators DACL; `umask` guidance | SV-07, SV-08, SV-09 |
| **O4** Only the intended collector library is loaded | DLL planting in CWD or `%PATH%` on Windows; bare-name preload on Linux | Fully-qualified load path, `LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR`, relative `%PATH%` entries filtered; installed path for `LD_PRELOAD` | SV-12, SV-13 |
| **O5** Session control is private to the user | Another user pauses/stops a run; squats the segment name; a stale world-writable segment is reused | Per-euid names, `0600` creation, owner/mode verification before mapping, per-run random ids for launcher-collector segments, foreign owner refused | SV-14..SV-19 |
| **O6** Failures are visible, never silent, and never kill the user's application | Injection failure exiting 0; collector `exit()` inside the target; orphaned suspended target; collector self-deadlock; unreleased collector memory | `[ERROR]` + non-zero exit at the launcher; collector degrades to "no control channel"; suspended target terminated on failure; thread-local initialization before collector locks; descriptor and payload ownership | SV-21..SV-24, SV-32, SV-34, SV-36 |
| **O7** Binaries carry standard exploit mitigations | Missing stack protector / CET / RELRO / NX / PIE / DEP / ASLR / CFG | `cmake/Hardening.cmake` applied to all targets and sub-builds | SV-25, SV-26 |
| **O8** Third-party, script and native code meets baseline | Known-bad Python patterns; unpinned dependencies; C++ defects reachable from traced API calls | Bandit gate; pinned third-party commits (`cmake/ThirdPartyVersions.cmake`); nightly Coverity with per-release disposition | SV-27, SV-28, SV-35 |
| **O9** Secure by default | Metrics / dashboard / wide permissions on without opt-in | Defaults table in `doc/secure_deployment.md` | SV-29, SV-30, SV-37 |

## 6. Test case list

Priority: **P1** blocks a release; **P2** must pass before the release
checklist is signed; **P3** tracked, failure requires a documented decision.
Automation: **A** automated in CI on every pull request; **R** automated,
run per release (fuzz campaigns, `test/security` scripts); **M** manual.

| ID | Pri | Aut | Test | Pass criterion | Where |
|---|---|---|---|---|---|
| SV-01 | P1 | A | Command-line parser: invalid / out-of-range / oversized values for every option; schema output valid | Every invalid value rejected with `[ERROR]` and non-zero exit; `fuzz_cli_args` reproducers crash-free; schema JSON valid | `fuzz_cli_args`, `print_options_schema` |
| SV-02 | P1 | A | Environment numbers (`VTUNE_LITE_*`) with garbage, overflow, trailing text | Accepted number is the one applied; others fall back to the documented default or report | `fuzz_env_numbers`, `fuzz_sample_lists` |
| SV-03 | P1 | A | Metric configuration parser and validator on malformed files | Rejection names the key; no partial tree used; shipped example accepted | `metric_config_parser` |
| SV-04 | P1 | A | Kernel filter lists (inline and file) with unbalanced quotes, empty entries, long lines | No crash; filters applied as documented (substring) | `fuzz_kernel_filter` |
| SV-05 | P1 | A | Target ELF/ZeBin modules with truncated, overlapping and out-of-range sections and DWARF | No crash, no out-of-bounds read (ASan in fuzz build); module loses source correlation only | `fuzz_elf64` |
| SV-06 | P2 | A | Intermediate files (`.kprops`, `.ktime`, `.metrics`, sampling segments, KMD trace) corrupted | No crash or hang; incomplete records dropped | `fuzz_kernel_props`, `fuzz_metric_query`, `fuzz_stall_sampling`, `fuzz_kmd_trace`, `fuzz_metric_samples` |
| SV-07 | P1 | A | Linux logger-managed output after GPU runs with `umask 022` and `000` | Nonempty JSON trace, host-timing summary and metric CSV produced; output directories `0700`, files `0600`, owner euid | CI step `Security-runtime-tests` (Linux), `test/security_runtime_test.py` (permissions) |
| SV-08 | P1 | A | Windows metric temporary-folder ACL, inspected inside an injected CPU-only target on an ACL-capable volume | Protected DACL grants full inheritable access only to the invoking user, SYSTEM and Administrators; two runs have distinct 24-hex-digit names; folders removed at exit | CI step `Security-runtime-tests` (Windows), `test/security_runtime_test.py` (windows-acl) |
| SV-09 | P2 | M | Windows temp folder on a FAT/exFAT volume | Tool warns and continues; warning text present | Release checklist |
| SV-10 | P1 | A | Application name / `PMI_RANK` containing `/`, `\`, `..`, `.`, NUL, control and shell characters, empty | `SanitizePathComponent` returns one safe component (`[A-Za-z0-9._-]`, fallback for empty/`.`/`..`); the original name is only inside the trace | `sanitize_path` |
| SV-11 | P2 | A | Symbolic links in Linux logger paths: links owned by the user (symlinked home, `/dev/stdout`) and, when the test runs as root, links owned by another user placed as the file, as a parent directory and dangling, including reopening after fork | A link owned by another user is refused with a message naming it; destination contents/mode and the links are unchanged; no file or directory is created through it. Links owned by the user or root are followed; directories the tool creates are `0700` and never links | CI step `Security-runtime-tests` (Linux), `test/security_runtime_test.py` (symlinks) |
| SV-12 | P1 | A | Windows: harmless decoy DLLs planted in CWD and a relative PATH entry; incomplete collector installation | LibraryLoader refuses a bare decoy name; launcher loads the installed collector, never the decoy; missing installed collector causes an error rather than a search-path fallback | CI step `Security-runtime-tests` (Windows), `test/security_runtime_test.py` (dll-loading) |
| SV-13 | P2 | M | Linux: `LD_PRELOAD` value set by the launcher | Absolute installed path; bare-name fallback only when neither install location exists, and documented | Review per change to `vtune_lite.cc` launch path |
| SV-14 | P1 | A | Fresh session segment mode and owner; end to end on a GPU machine: start-paused session, resume/pause/stop from another shell, segment gone after stop | 0600, owner euid; unlinked after stop; control commands succeed | `shared_memory`; `test/security/session_control_linux.sh` B1, H1, H2; `session_control_windows.ps1` W1 |
| SV-15 | P1 | R | Another user pre-creates the session name (`0600` and `0666`); Windows: mapping with a deny ACL under our name | Launcher and `--stop` refuse with "owned by another user" / "created under another account", non-zero exit, segment untouched, never reported as "stopped" | `test/security/session_control_linux.sh` D1, D2, E3 (second local user); `session_control_windows.ps1` W4 |
| SV-16 | P1 | A | Owned segment left world-accessible by an older build (unit test; on a GPU machine also: launcher run refused, stop works and unlinks) | Launcher refuses it (message names the file to remove); collector refuses to read it and keeps collecting without control; stop still works and unlinks | `shared_memory`; `test/security/session_control_linux.sh` C1, C2, F2 |
| SV-17 | P1 | R | Old fixed metric-control names squatted by another user; nested launcher inside a `-k` run; launcher killed mid-run | `-k` run unaffected (per-run ids); inner run gets its own `VTUNE_LITE_ControlId`; the next launcher sweeps the dead run's `..._control_<id>` segments and only those | `test/security/session_control_linux.sh` D3, D4, G1, G2; `session_control_windows.ps1` W5 |
| SV-18 | P2 | R | Concurrent runs by the same user (8 simultaneous `-k` launches, 8 named sessions on Windows); `--stop` hammer during 40 session starts | All runs succeed; no "was not stopped before reusing" from a fresh segment; no create/lock failures; no leftover segment | `test/security/session_control_linux.sh` E1, E2, I1; `session_control_windows.ps1` W6 |
| SV-19 | P2 | A | Descriptor and mapping cleanup on every failure path | `/proc/self/fd` count unchanged; `GetPtr()` null after failed attach | `shared_memory` |
| SV-20 | P2 | A | Analysis scripts on malformed CSV / JSON / tar / INI, metrics-server requests | Clean rejection (listed exception types) only; no other exception, no hang | `fuzz_analyzeperfmetrics`, `fuzz_mergetrace`, `fuzz_summary`, `fuzz_categorize`, `fuzz_roofline_csv`, `fuzz_metrics_server`, `fuzz_perfdashboard_upload` |
| SV-21 | P1 | A | Windows: injection of an invalid collector PE image | Initialization error and exit code 1; target does not report successful execution; no target process remains after a bounded wait | CI step `Security-runtime-tests` (Windows), `test/security_runtime_test.py` (injection-cleanup) |
| SV-22 | P1 | R | Collector cannot attach to its session segment (foreign, loose, unmappable) in a forked child | Child runs to completion with exit 0 and is still profiled; `control is unavailable in this process` warning on stderr; no `exit()` from the collector | `test/security/session_control_linux.sh` F1, F2 |
| SV-23 | P1 | A | Launcher error paths exit non-zero | Bad option or value, missing collector, unlaunchable target | `fuzz_cli_args`, `print_options_schema`; missing collector / unlaunchable target on the release checklist |
| SV-24 | P2 | A | Signal / abnormal termination still flushes and tears down; `--teardown-on-signal` rejects `0`, empty and non-numeric values | Both signal tests pass with metric output present; invalid values give `[ERROR] Invalid value` and non-zero exit | `ze_gemm_metric_sigint`, `ze_gemm_metric_sigterm`, `fuzz_cli_args` |
| SV-25 | P1 | A | Linux binaries: stack protector, stack clash protection, CET, FORTIFY, RELRO, NX stack, PIE | `.github/scripts/check_hardening.sh` passes for launcher, collector and MPI library (default and L0-only builds) | CI step `Check-hardening-flags` |
| SV-26 | P1 | A | Windows binaries: DEP (NX compatible), ASLR (dynamic base, high-entropy VA), Control Flow Guard | `dumpbin /headers` shows all four characteristics for `vtune-lite.exe` and `vtune_lite_tool.dll` (`/GS` has no PE flag; it is asserted by the compile flags in `cmake/Hardening.cmake`) | CI step `Check-hardening-flags` (Windows) |
| SV-27 | P1 | A | Bandit over `scripts/` and `test/` with the project configuration | No finding at the configured severity; every `# nosec` has a rationale on the preceding line | CI step `Bandit` |
| SV-28 | P2 | A | Third-party sources fetched at pinned commits (Level Zero, IGA, compute runtime, OpenCL headers, protobuf, Abseil, ittapi) and verified tarball hashes (Perfetto); every pin reported to the dependency graph | Build step fails when a pin or hash does not match; `submit_dependencies.py --check` fails when a pin in `cmake/ThirdPartyVersions.cmake` has no package mapping, so the dependency graph / SBOM export and Dependabot cover all of them | `Build-vtune-lite`; nightly step `Check that every pin is mapped` (`dependency_submission.yml`) |
| SV-29 | P2 | M | Defaults table review | Each row of the defaults table in `doc/secure_deployment.md` matches the shipped default (metrics off, verbose off, web viewers off / `localhost`, owner-only output, ...) | Release checklist |
| SV-30 | P2 | A | Open a selected trace, HTTP/HTTPS metrics and a Bokeh dashboard on loopback; exercise valid, absent and stale browser grants, session and WebSocket routes, and invalid dashboard selections | Only the chosen trace is served; private launch files keep grants off browser command lines. Listeners bind to loopback; valid grants open reports without an interactive login, while unauthorized clients cannot obtain profiling data. HTTPS uses a launch grant separate from the TLS key. Dashboard errors do not render query text as markup. | CI step `Security-runtime-tests` (Linux), `test/test_uniview_routing.py`, `test/test_dashboard_bridge.py`, `test/test_dashboard_data.py`; private launch files (Linux and Windows), `test/test_metrics_access.py` |
| SV-31 | P1 | A | Windows: command line handed to `CreateProcess` built from the argument vector -- paths with spaces, embedded quotes, backslash runs, empty and option-like values, DBCS trail byte `0x5c` (CWE-88) | Every argument reaches the child as exactly one argument, unchanged, when split by the `CommandLineToArgvW` rules; expected strings match | `windows_cmdline` |
| SV-32 | P1 | A | A fresh thread's first Level Zero call destroys an unsignaled event or resets an event on an immediate command list | Both modes complete within the 60-second deadline natively and under profiling; unknown workload arguments fail instead of silently selecting destruction | `event_thread_destroy`, `event_thread_reset` |
| SV-34 | P2 | A | Collector descriptor/buffer/payload ownership, command-list handle reuse and late destroy callbacks, plus cross-thread regular-list reset/destroy | Sanitizer-backed replay checks normal/finalized teardown and stubbed native-resource retirement: old-context allocations are reclaimed, pending storage stays alive, failed/old destroy callbacks preserve live replacement state, and reset retains reusable timestamp slices. GPU metric-query cases retain metric rows after cross-thread cleanup while the submitter remains alive without draining its own queries | `fuzz_collector_lifetime`, `ze_gemm_metric_thread_reset`, `ze_gemm_metric_thread_destroy` |
| SV-35 | P1 | R | Coverity static analysis of the C++ sources (security, concurrency and constraint checkers), managed internally | Every outstanding CID is dispositioned in Coverity Connect before a release: fixed, or classified False Positive / Intentional with a comment; no undispositioned High or Critical defect | managed internally; disposition review per release |
| SV-36 | P1 | A | `--stop` of a named session while the target still has GPU work in flight, 20 rounds: the collector flushes from its watcher thread outside any tracing callback while holding its submission lock | Every round: target exits 0, no `terminate called` / `Resource deadlock avoided` in its output, non-empty device timing report; a round where the target finishes before `--stop` is reported Skipped, never failed | `ze_gemm_session_stop` |
| SV-37 | P2 | M | Agent skill text under `skills/`: the commands it tells an agent to run | No command needs root or administrator rights or changes a system setting (such as the `paranoid` sysctl); counter access and elevated runs are left to the user, as `doc/secure_deployment.md` ("Agent skill") says | Review per change to `skills/` |

## 7. Configuration verification

The settings that widen the tool's reach (`doc/secure_deployment.md`,
"Settings that change the attack surface") are verified as follows:

| Setting | Default | Verification |
|---|---|---|
| Metric collection (`--metric-query`, `--metric-sampling`, `--stall-sampling`) | off | SV-29; functional tests exercise both states |
| Session control (`--session`) | off | SV-14..SV-19 |
| Following child processes (`--follow-child-process`) | on | SV-22, functional `conditional_trace` |
| Dashboard / metrics server | not started; `localhost` | SV-30 |
| Output directory | current directory, owner-only files | SV-07, SV-08 |
| `umask` guidance (`077`, or `027` for group sharing) | documentation | SV-29 (text matches behavior) |

## 8. Execution and reporting

* **Every pull request:** `A` tests run on their applicable Linux (PVC, BMG) or
  Windows runners as specified above; merge requires green runs, the hardening
  and Bandit gates included.
* **Every release:** the `R` tests are executed -- fuzz campaigns per
  `test/fuzz/README.md` (evidence packed by `make_evidence.py`), the
  `test/security` session-control scripts on a Linux GPU machine with a second
  local user and on a Windows GPU machine -- and the
  `M` checklist is walked on Linux and Windows. Results are recorded in the
  release notes' validation section with the commit tested.
* **Findings:** a failed `A`/`R` test is a blocking defect. A security finding
  is handled through `doc/vulnerability_handling.md`; a fix adds a test to this
  plan (new `SV-nn`) so it cannot regress.

## 9. Open items

* Add a regression for regular-list event reset after an explicit flush; SV-32
  covers fresh-thread destruction and immediate-list reset, not that state.
* The cross-user session-control scenarios (SV-15, SV-17, SV-22) run per
  release from `test/security/` on GPU machines with a second local user; they
  are not in CI.
* Extend SV-07/SV-11 beyond logger-managed output and pre-created symlinks
  (auxiliary writers, hard links and concurrent filesystem changes), and SV-21
  beyond the invalid-image injection failure. The current automated cases do
  not claim coverage of these additional paths.
* Add a fuzz target for the metric-configuration text parser (`ConfigNode`),
  today covered by unit tests only (SV-03).
* Propagate the child's exit status in the Linux metric/KMD launch paths so
  SV-23 covers a target that fails after launch.

## 10. When to revisit

* Any change that adds a command-line option, an environment variable, a file
  the tool reads, a shared resource (file, shared memory, socket), or a new
  error path: extend the traceability table and add or update an `SV` test in
  the same pull request.
* A new platform or build configuration: re-run SV-25/SV-26 against it.
* A reported vulnerability or a fuzz finding: add the reproducer to
  `test/fuzz/regression` and a row to section 6.
* At least once per release, review sections 1-5 against the current code.
