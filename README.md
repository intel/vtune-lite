# Intel® VTune™ Lite

## Introduction

Intel® VTune™ Lite (command `vtune-lite`) is a performance tool for Intel® oneAPI applications. It traces and profiles host/device activities, interactions, and hardware utilization for
Intel® GPU applications.

<!-- OSS-STRIP-BEGIN -->
Security properties, secure defaults and the settings that widen the tool's
reach are described in [doc/secure_deployment.md](doc/secure_deployment.md);
how untrusted input is validated in
[doc/input_validation_and_error_handling.md](doc/input_validation_and_error_handling.md);
how the security properties are tested in
[doc/security_validation_plan.md](doc/security_validation_plan.md);
to report a vulnerability see [SECURITY.md](SECURITY.md); how one is
handled once reported in [doc/vulnerability_handling.md](doc/vulnerability_handling.md).

## Migrating from unitrace

Intel® VTune™ Lite 3.0.0 is the former unitrace tool, renamed. The old names are not kept as aliases, so scripts and environment settings must be updated:

| unitrace | vtune-lite |
|---|---|
| `unitrace` executable | `vtune-lite` (`vtune-lite.exe` on Windows) |
| `libunitrace_tool.so`, `libunitrace_mpi.so` (`unitrace_tool.dll`, `unitrace_mpi.dll`) | `libvtune_lite_tool.so`, `libvtune_lite_mpi.so` (`vtune_lite_tool.dll`, `vtune_lite_mpi.dll`) |
| `UNITRACE_*` environment variables | `VTUNE_LITE_*` |
| `PTI_ENABLE_COLLECTION`, `PTI_DEVICE_ID`, `PTI_SUB_DEVICE_ID` | `VTUNE_LITE_ENABLE_COLLECTION`, `VTUNE_LITE_DEVICE_ID`, `VTUNE_LITE_SUB_DEVICE_ID` |
| CMake targets `unitrace`, `unitrace_tool`, `unitrace_mpi` | `vtune_lite`, `vtune_lite_tool`, `vtune_lite_mpi` |
| `-DUNITRACE_*` CMake options | `-DVTUNE_LITE_*` |
| `unitraceVersion`, `unitrace_args` keys in the config log | `vtuneLiteVersion`, `vtune_lite_args` |
| `uniview.py`, `tracemerge/mergetrace.py`, `metrics/analyzeperfmetrics.py` scripts | `vtune-lite-view`, `vtune-lite-mergetrace`, `vtune-lite-perfmetrics` commands in `bin/` (no `.py` suffix), each with a manual page |
| `addrasm.py`, `summary/summary.py`, `summary/categorize.py` scripts | modules of the `vtune_lite_tools` package: `python3 -m vtune_lite_tools.addrasm`, `vtune_lite_tools.summary.summary`, `vtune_lite_tools.summary.categorize` |
| `import uniview`, `import analyzeperfmetrics`, `import mergetrace`, ... from `scripts/` | `from vtune_lite_tools import view, perfmetrics, mergetrace, ...` with `share/vtune-lite/python` (or `scripts/`) on `sys.path`; see [Command-line tools and their Python modules](#command-line-tools-and-their-python-modules) |
| `combined_trace*.json` written by `uniview.py` | same file names, written by `vtune-lite-view` |

The command-line options are unchanged. The earlier history of the tool, under the old name, is in [intel/pti-gpu](https://github.com/intel/pti-gpu) under `tools/unitrace`.

## Supported Platforms

- Linux
- Windows
- Intel® oneAPI Base Toolkits
- Intel® GPUs

## Requirements

- CMake 3.22 or above (CMake versions prior to 3.22 are not fully tested or validated)
- C++ compiler with C++17 support
- Intel® oneAPI Base Toolkits
- Python 3.11 or later for running the tools (CMake accepts Python 3.10 or later for building)
- Matplotlib 3.8 or later (https://matplotlib.org/)
- Pandas 2.2.1 or later (https://pandas.pydata.org/)
- Bokeh 3.9 or later (https://bokeh.org/)
- [cryptography](https://cryptography.io/) 41 or later for generating and renewing localhost HTTPS certificates; not required for trace-only viewing
- Intel® MPI (optional)

## Build and Install

vtune-lite is self-contained: its common headers live in `utils/`, test-only
helpers in `test/utils/`, and its CMake helpers and header-fetch scripts in
`cmake/` and `scripts/`. Nothing in this repository depends on the
repository-level `utils/`, `tools/utils/` or `build_utils/` directories.

```sh
set up Intel® oneAPI environment
set up Intel® MPI Environment (optional)
```

### Linux

```sh
cd <path-to-vtune-lite-repo>
mkdir build
cd build
cmake -DCMAKE_BUILD_TYPE=Release ..
make
or
cmake -GNinja -DCMAKE_BUILD_TYPE=Release ..
ninja
or
cmake -DCMAKE_BUILD_TYPE=Release -DBUILD_WITH_MPI=<0|1> ..
make
or
cmake -DCMAKE_BUILD_TYPE=Release -DBUILD_WITH_MPI=<0|1> -DCMAKE_INSTALL_PREFIX=<installpath> ..
make install
or
make install
```

Without `-DCMAKE_INSTALL_PREFIX`, `make install` installs under CMake's default, `/usr/local` (`bin/`, `lib/`, `share/`, `etc/` below it). The installed `vtune-lite-*` commands run with `/usr/bin/python3` (their `#!` line); a distribution whose `python3` is older than the 3.11 they need builds with `-DVTUNE_LITE_PYTHON=/usr/bin/python3.11` (or whichever newer interpreter it ships) and makes the package depend on it. Installing runs that interpreter (when present and new enough, else the one found at configure time) to byte-compile the tools' modules; `-DVTUNE_LITE_BYTE_COMPILE=OFF` skips that.

Packaged builds add **-DVTUNE_LITE_INSTALL_MAN_PAGE=ON** to install the manual pages `vtune-lite(1)`, `vtune-lite-view(1)`, `vtune-lite-mergetrace(1)` and `vtune-lite-perfmetrics(1)` (`doc/*.1.in`) under `<installpath>/share/man/man1`; read them with `man -M <installpath>/share/man vtune-lite`. To build a distribution package, configure for the system prefix and stage the install tree with `DESTDIR`:

```sh
cmake -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr -DCMAKE_INSTALL_SYSCONFDIR=/etc \
      -DVTUNE_LITE_INSTALL_MAN_PAGE=ON ..       # add -DCMAKE_INSTALL_LIBDIR=lib64 where the distribution uses it
make
DESTDIR=/tmp/stage make install               # /tmp/stage/usr/bin/vtune-lite, /tmp/stage/etc/vtune-lite/...
```

The install tree follows the GNU/FHS layout: the distribution packages install it under `/usr` (`-DCMAKE_INSTALL_PREFIX=/usr -DCMAKE_INSTALL_SYSCONFDIR=/etc`, and `-DCMAKE_INSTALL_LIBDIR=lib64` where the distribution uses it); a source build defaults to `/usr/local`:

| Installed | Content |
|---|---|
| `bin/vtune-lite` | the launcher |
| `bin/vtune-lite-view`, `vtune-lite-mergetrace`, `vtune-lite-perfmetrics` | the command-line tools (Python entry points) |
| `lib/libvtune_lite_tool.so` (`lib64/` where applicable) | the collector; `libvtune_lite_mpi.so` with MPI |
| `share/vtune-lite/python/vtune_lite_tools/` | the tools' Python modules (private package, byte-compiled at install time for `/usr/bin/python3`; `-DVTUNE_LITE_BYTE_COMPILE=OFF` to skip, e.g. for a Debian package built with `dh_python3`, which byte-compiles on the target itself) |
| `etc/vtune-lite/metrics/config/<platform>/` | metric analysis presets for `vtune-lite-perfmetrics -f` |
| `share/man/man1/vtune-lite.1`, `vtune-lite-view.1`, `vtune-lite-mergetrace.1`, `vtune-lite-perfmetrics.1`, `share/doc/vtune-lite/` | manual pages, this guide, licenses, examples |

From a source checkout, without installing: `scripts/vtune-lite-view ...` (links to the launcher `scripts/vtune-lite-tool`, which also takes the tool as its first argument: `scripts/vtune-lite-tool view ...`), the same commands in a build tree (`build/scripts/vtune-lite-view ...`), or `python3 -m vtune_lite_tools.<module> ...` with `scripts/` on `PYTHONPATH` (the modules are in `scripts/vtune_lite_tools/`).

### Command-line tools and their Python modules

The post-processing scripts moved into one Python package; the three that users run routinely are installed as commands without a language suffix, each with a manual page (`man vtune-lite-view`), the others are run as modules. If you call the scripts by their former names, use the commands below; if you import them from your own Python code, import the package:

| Former script | Command | Module |
|---|---|---|
| `uniview.py` | `vtune-lite-view` | `vtune_lite_tools.view` |
| `tracemerge/mergetrace.py` | `vtune-lite-mergetrace` | `vtune_lite_tools.mergetrace` |
| `metrics/analyzeperfmetrics.py` | `vtune-lite-perfmetrics` | `vtune_lite_tools.perfmetrics` |
| `metrics/perfdashboard.py` | (started by `vtune-lite-view --dashboard`; needs bokeh) | `vtune_lite_tools.perfdashboard` |
| `addrasm.py` | (module only: `python3 -m vtune_lite_tools.addrasm`) | `vtune_lite_tools.addrasm` |
| `summary/summary.py` | (module only: `python3 -m vtune_lite_tools.summary.summary`) | `vtune_lite_tools.summary.summary` |
| `summary/categorize.py` | (module only: `python3 -m vtune_lite_tools.summary.categorize`) | `vtune_lite_tools.summary.categorize` |

The package is private to vtune-lite (it is not in `site-packages`), so a script that imports it adds its directory to the module search path first: `share/vtune-lite/python` under the install prefix (`/usr/share/vtune-lite/python` for a distribution package), or `scripts/` of a source checkout.

```python
import sys
sys.path.insert(0, "/usr/share/vtune-lite/python")

from vtune_lite_tools.mergetrace import merge_trace_files
merge_trace_files(["rank0.json", "rank1.json"], "combined.json")

from vtune_lite_tools import perfmetrics      # needs pandas and matplotlib
perfmetrics.main(perfmetrics.ParseArguments(["-q", "metrics.csv"]))
```

Equivalently, `PYTHONPATH=/usr/share/vtune-lite/python python3 myscript.py`, or run a module directly: `python3 -m vtune_lite_tools.view -t myapp.pftrace`. Each command is the module's `main()` / `run()`; `vtune-lite-<tool> --help` lists its options.

### Windows

```sh
cd <path-to-vtune-lite-repo>
mkdir build
cd build
cmake -G "NMake Makefiles" -DCMAKE_BUILD_TYPE=Release ..
nmake
or
cmake -GNinja -DCMAKE_BUILD_TYPE=Release ..
ninja
or
cmake -G "NMake Makefiles" -DCMAKE_BUILD_TYPE=Release -DBUILD_WITH_MPI=0 ..
nmake
or
cmake -G "NMake Makefiles" -DCMAKE_BUILD_TYPE=Release -DBUILD_WITH_MPI=0 -DCMAKE_INSTALL_PREFIX=<installpath> ..
nmake
or
nmake install
```

The **BUILD_WITH_MPI=<1/0>** setting enables/disables MPI profiling support (enabled for Linux and disabled for Windows by default).

In addition to BUILD_WITH_MPI, one or more of the following settings can also be passed to cmake:\
**BUILD_WITH_ITT=<1/0>** to enable/disable oneCCL/oneDNN profiling support (enabled by default),\
**BUILD_WITH_XPTI=<1/0>** to enable/disable SYCL/Unified Runtime profiling support (enabled by default),\
**BUILD_WITH_OMP=<1/0>** to enable/disable OpenMP profiling support (enabled by default),\
**BUILD_WITH_OPENCL=<1/0>** to enable/disable OpenCL profiling support (enabled by default),\
**BUILD_WITH_L0=<1/0>** to enable/disable Level Zero profiling support (enabled by default).

All of these settings also accept ON/OFF (case-insensitive).

The build needs the Level Zero, compute-runtime and IGA API headers (and the ITT sources if **BUILD_WITH_ITT** is on). Level Zero, OpenCL and IGA headers installed on the system are used when they are new enough; otherwise the pinned versions are fetched from GitHub at build time. The pinned revisions and the minimum installed versions of all third-party dependencies are listed in one place, [cmake/ThirdPartyVersions.cmake](cmake/ThirdPartyVersions.cmake). The Level Zero driver extension headers of compute-runtime come from the driver's development package when it is installed and new enough (`libze-intel-gpu-dev` on Debian/Ubuntu, `intel-level-zero-gpu-devel` on RPM distributions, declaring `zetIntelMetricTypeIpBitsExp`, i.e. driver 26.49 or newer); otherwise they are taken from the source tree given by **-DVTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR=<path>**, or fetched if it is not set. The OpenCL tracing headers of compute-runtime, which no package ships, are vendored under [third_party/compute-runtime/include](third_party/compute-runtime/include). To build without network access, pass **-DVTUNE_LITE_FETCH_THIRD_PARTY=OFF** (default is ON): nothing is fetched, and the configuration fails with a message naming whatever is missing. With fetching off, also pass **-DBUILD_WITH_ITT=0**.

For Perfetto output, point the build at existing checkouts instead of fetching: **VTUNE_LITE_PERFETTO_SRC_DIR** (google/perfetto at **PERFETTO_TAG**) and **VTUNE_LITE_PROTOBUF_SRC_DIR** (protobuf at **PROTOBUF_TAG**). Like **VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR**, each can be passed with **-D** or set as an environment variable. protobuf is built into the build directory, never inside its source tree. An installed protobuf is used if found: `protoc` and the CMake package with a position-independent static `libprotobuf` of the same release (from v22 also static Abseil), at least **VTUNE_LITE_MIN_PROTOBUF_VERSION**; otherwise protobuf is built from source. If Perfetto or protobuf is unavailable with fetching off, the build produces JSON traces only.

Example:

```
cmake -DBUILD_WITH_ITT=0 -DBUILD_WITH_XPTI=0 -DBUILD_WITH_MPI=0 -DBUILD_WITH_OPENCL=0 ..
```

## Test

After vtune-lite is built, run test_vtune_lite.py from any directory. The
vtune-lite build directory may have any name; when **--vtune-lite-build-dir** is
not given it is detected in this order:

1. the `VTUNE_LITE_BUILD_DIR` environment variable;
2. the current directory, or its nearest parent inside the repository, that is a
   vtune-lite build (holds `CMakeCache.txt` and `vtune-lite` or `bin/vtune-lite`);
   directories above the repository are not searched;
3. the only vtune-lite build directly under `<repo root>`; when there are several,
   the harness lists them and stops, asking for **--vtune-lite-build-dir**;
4. `<repo root>/build`.

```sh
cd <any build dir>              # e.g. build-release
python <path to>/test/test_vtune_lite.py
```

For a build outside the repository, or to choose among several builds, point the
harness at it explicitly (a build that places binaries under `<build>/bin` is
recognised too):

```sh
python test_vtune_lite.py --vtune-lite-build-dir <build>
```

By default, command **python test_vtune_lite.py** builds and runs all the tests of the **cpp-test** group, the fuzz tests included. The fuzz tests are the `[fuzz_*]` blocks of **test/tests.txt**: test_vtune_lite.py builds the fuzz targets in **test/fuzz/** (see [test/fuzz/README.md](/test/fuzz/README.md)) with clang into `<vtune-lite build>/test/fuzz_build`, and each test replays one target's seed corpus and regression inputs. They need no GPU. The C++ targets build with clang from PATH or, when oneAPI is loaded (setvars.sh), the clang oneAPI ships; they are reported as Skipped off Linux or without a clang that links libFuzzer, the Python ones without atheris. **--test-name 'fuzz_*'** runs only the fuzz tests (and builds only the fuzz targets).
If the tests are already built and rebuilding the tests is not needed, you can use **--run** to skip building the tests:

```sh
python test_vtune_lite.py --run
```

**--run** first removes the earlier logs, results and metric scratch of the selected tests (all tests when **--test-name** is omitted), so a report left by an earlier run cannot decide the outcome of this one. The workload build tree is kept. Do not share an output directory (**--output-dir**) between concurrent runs. **--run** stops before deleting anything if the test binaries or vtune-lite are missing.

The test workloads are built incrementally in **test/cpp_test/build** and then
installed into the vtune-lite build directory, so a clean vtune-lite build does not
rebuild them. Logs and vtune-lite output go to the build directory too:

```
<vtune-lite build>/test/bin/<workload>/            one directory per workload: binary and .spv kernels
<vtune-lite build>/test/output/cpp_test/logs/      one <test>.<scenario>.log per scenario
<vtune-lite build>/test/output/cpp_test/results/<test>/  vtune-lite output files, one directory per test
<vtune-lite build>/test/output/python_test/...     the same for --test-group python-test
```

`<vtune-lite build>` is `--vtune-lite-build-dir` when given, otherwise
**build**. `--output-dir <dir>` writes logs and results to
`<dir>/cpp_test` (or `<dir>/python_test`) instead. On Windows, use it when the
checkout path is long: vtune-lite output paths must stay under MAX_PATH (260
characters).

The test suite is defined in **test/tests.txt**: each test is a block with
its command line, the platforms it runs on, and the vtune-lite option scenarios
it is exercised with (defaulting to the shared `[defaults]` scenario matrix).
The file's header documents the full format.

To see every test with its resolved scenario matrix on the current platform:

```sh
cd test
python test_vtune_lite.py --list
```

To add a new test, for example **mytest**: add its workload under
**test/cpp_test/mytest/** with a `CMakeLists.txt` building and installing it
(`install(TARGETS mytest RUNTIME DESTINATION bin COMPONENT mytest)`, plus
`install(FILES ...)` for any file the binary loads from its own directory),
add an `add_subdirectory(mytest)` line in **test/cpp_test/CMakeLists.txt**,
and declare it in **test/tests.txt**:

```
[mytest]
command  = run_test.py mytest <args>
```

With no further keys it runs the default scenario matrix on all platforms;
add `platform`, `scenario`, `skip-scenario` or `options` lines to specialize
(see the header of tests.txt).

Fuzz harnesses for the inputs vtune-lite parses are in **test/fuzz/** (see [test/fuzz/README.md](/test/fuzz/README.md)).

<!-- OSS-STRIP-END -->

## Run

```sh
vtune-lite [options] <application> [args]
```

The options can be one or more of the following:

```
--call-logging [-c]                           Trace host API calls
--host-timing  [-h]                           Report host API execution time
--device-timing [-d]                          Report kernel execution time
--ccl-summary-report [-r]                     Report CCL execution time summary
--kernel-submission [-s]                      Report append (queued), submit and execute intervals for kernels
--device-timeline [-t]                        Report device timeline
--timestamp-resync-interval <interval>        Query the device timestamp from the driver at most once per <interval> us per thread and device, and extrapolate it in between (Level Zero only; default is 10000 us, 0 queries on every submission)
--opencl                                      Trace OpenCL
--chrome-omp-logging                          Trace OpenMP
--chrome-mpi-logging                          Trace MPI
--chrome-syclrt-logging                       Trace SYCL runtime
--chrome-ur-logging                           Trace Unified Runtime (implementation layer beneath the SYCL runtime)
--chrome-sycl-logging                         Trace SYCL runtime and Unified Runtime (same as --chrome-syclrt-logging --chrome-ur-logging)
--chrome-ccl-logging                          Trace oneCCL
--chrome-dnn-logging                          Trace oneDNN
--chrome-call-logging                         Trace Level Zero and/or OpenCL host calls
--chrome-kernel-logging                       Trace device and host kernel activities
--chrome-device-logging                       Trace device activities
--chrome-itt-logging                          Trace activities in applications instrumented using Intel(R) Instrumentation and Tracing Technology APIs
--chrome-no-thread-on-device                  Trace device activities without per-thread info
                                              Device activities are traced per thread if this option is not present
--chrome-no-engine-on-device                  Trace device activities without per-Level-Zero-engine-or-OpenCL-queue info.
                                              Device activities are traced per Level-Zero engine or OpenCL queue if this option is not present
--chrome-event-buffer-size <number-of-events> Size of event buffer on host per host thread (default is -1 or unlimited)
--output-format <format>                      Timeline trace format: "protobuf" (Perfetto, default) or "json" (Chrome trace)
--verbose [-v]                                Enable verbose mode to show kernel shapes
                                              Kernel shapes are always enabled in timelines for Level Zero backend
--demangle                                    Demangle kernel names. For OpenCL backend only. Kernel names are always demangled for Level Zero backend
--no-kernel-signature                         Show kernel names without their signatures, e.g. allreduce_small_impl() instead of
                                              allreduce_small_impl(void const**, ...)::{lambda...}. Kernel shapes are kept
                                              Full signatures are shown if this option is not present
--separate-tiles                              Trace each tile separately in case of implicit scaling
--tid                                         Output TID in host API trace
--pid                                         Output PID in host API and device activity trace
--output [-o] <filename>                      Output profiling result to file
--conditional-collection                      Enable conditional collection. This option is deprecated. Use --start-paused instead
--start-paused                                Start the tool with tracing and profiling paused
--output-dir-path <path>                      Output result to a flat directory
--result-dir <path>                           Output result to a hierarchical directory
--metric-query [-q]                           Query hardware metrics for each kernel instance (Level Zero only)
--metric-sampling [-k]                        Sample hardware performance metrics for each kernel instance in time-based mode
--group [-g] <metric-group>                   Hardware metric group (ComputeBasic by default)
--sampling-interval [-i] <interval>           Hardware performance metric sampling interval in us (default is 50 us) in time-based mode
--device-list                                 Print available devices
--metric-list                                 Print available metric groups and metrics
--metric-config <filename>                    Configuration file with metrics to collect
--gen-metric-config <filename>                Generate a metric configuration file template with all supported predefined and programmable metrics
--stall-sampling                              Sample hardware execution unit stalls. Valid for Intel(R) Data Center GPU Max Series and later GPUs
--skip-def-analysis                           Skip the dependency analysis behind the stall report's Dependency column and the .asm files' defs, which can take long for large kernels. Needs EU stall sampling (--stall-sampling, or -k -g EuStallSampling) or --capture-assembly
--capture-assembly                            Write the assembly of every kernel created to the asm directory. Valid with -q/-k; implied by --stall-sampling
--ranks-to-sample <ranks>                     MPI ranks to sample. The argument <ranks> is a list of comma separated MPI ranks
--devices-to-sample <devices>                 Devices ID to sample. The argument <devices> is a list of comma separated devices as reported
                                              by --device-list
--follow-child-process <0/1>                  0: Do not follow or profile child processes
                                              1: Follow and profile child processes (default)
--teardown-on-signal <signum>                 Try to gracefully shut down in case the application crashes or is terminated or <signum> is raised
                                              This option may change the application behavior so please use it carefully
--session <session>                           Name this session <session> for dynamic control. The argument <session> is an alphanumeric string
--pause <session>                             Pause session <session>. The argument <session> must be the same session named with --session option
--resume <session>                            Resume session <session>. The argument <session> must be the same session named with --session option
--stop <session>                              Stop session <session>. The argument <session> must be the same session named with --session option
--chrome-kmd-logging <script>                 Trace OS/KMD activities. The argument <script> file defines the OS kernel or device driver activities to trace
--include-kernels <kernel-filters>            Include kernels with names containing any of the kernel filter strings. The argument <kernel-filters> is a comma-separated list of strings
--include-kernels-file <kernel-filter-file>   Include kernels with names containing any of the kernel filter strings in the <kernel-filter-file>.
--exclude-kernels <kernel-filters>            Exclude kernels with names containing any of the kernel filter strings. The argument <kernel-filters> is a comma-separated list of strings
--exclude-kernels-file <kernel-filter-file>   Exclude kernels with names containing any of the kernel filter strings in the <kernel-filter-file>.
--chrome-kmd-logging <script>                 Trace OS/KMD activities. The argument <script> file defines the OS kernel or device driver activities to trace
--version                                     Print version
--help                                        Show this help message and exit. Please refer to the README.md file for further details.
```

By default, only Level Zero tracing/profiling is enabled. To enable OpenCL tracing and profiling, please use --opencl option.

## View

If one or more of the **--chrome-** options are used, a Perfetto **.pftrace** file, for example, **myapp.pftrace** is generated (or a **.json** file with **--output-format json**; see [Output Format](#output-format)). You can run the **vtune-lite-view** utility to view the data, assuming all required Python packages are installed:

```sh
vtune-lite-view -t <myapp.pftrace>
```

The `vtune-lite-*` commands are Python programs run by `/usr/bin/python3`. To run one with another interpreter (a venv or conda environment that has pandas, for example), or on Windows, where a file without a suffix is not runnable by name, give it to the interpreter: `python <installpath>/bin/vtune-lite-view -t <myapp.pftrace>`.

This utility launches the default browser and loads **myapp.pftrace** in **https://ui.perfetto.dev/**.

![Host-Device Timelines!](/doc/images/host-device-times.png)

If metric query (**--metric-query [-q]**) or metric sampling (**--metric-sampling [-k]**) or stall sampling (**--stall-sampling**) option is also enabled along with **--chrome-kernel-logging** or **--chrome-device-logging** option, you can view performance metrics of each kernel instance by selecting the kernel instance then following the metrics link in the **Arguments** in the browser.

    ```sh
     $ vtune-lite -k --chrome-kernel-logging -o perf.csv ./testapp
     ... ...

     [INFO] Log is stored in perf.1092793.csv
     [INFO] Timeline is stored in testapp.1092793.pftrace
     [INFO] Device metrics are stored in perf.metrics.1092768.csv

     $ vtune-lite-view -t testapp.1092793.pftrace -m perf.metrics.1092768.csv -f metrics/config/PVC/ComputeBasic.txt
    ```
    
![Performance Metrics Through Event Trace!](/doc/images/perfmetricstrace.png)
    
`vtune-lite-view` authorizes the browser profile it opens, then loads Perfetto. Select a kernel and follow **Arguments → metrics** in that same profile to open its PDF report or interactive dashboard (`--dashboard`). No login or environment variable is needed. A copied metrics link, a private window, or another local account without the launch session cannot read the report.

New kernel metrics links use HTTPS on `localhost:8000`. When viewing an older recording, an `http://localhost:8000/` metrics link redirects to the same path and query on `https://localhost:8000/`; the recording is not rewritten. On first HTTPS use, if neither file exists, the viewer generates `~/.vtune_lite/localhost.crt` and `~/.vtune_lite/localhost.key`. It registers **only the public localhost server certificate** for the current user: Windows uses `CurrentUser\Root`, macOS uses the login Keychain with an SSL policy for `localhost`, and Linux Chrome/Chromium uses NSS `certutil` or the system `libnss3` library. Your OS may ask for approval. The certificate is not a CA and no machine-wide store is changed. If registration is unavailable or your browser uses another trust store, trust the public certificate manually. You can instead supply a trusted pair with `--certificate FILE --key FILE`. Never share the private key.

If just one default file is missing, the viewer backs up the remaining regular file in `~/.vtune_lite/` and generates a fresh key and certificate. On HTTPS startup, both viewers renew managed certificates with 30 days or less remaining, retaining the private key. If trust registration fails during renewal, the viewer keeps the old certificate while it is still valid. Once expired, it switches to a new certificate and retries any pending registration on subsequent launches. Failed first-run registration is also retried; a successfully registered certificate is not silently re-imported. New viewer-generated certificates are managed automatically. To enroll an older self-signed localhost test pair, run `vtune-lite-view --enable-cert-renewal` once. Explicitly supplied certificates are never renewed.

If the browser does not open automatically, open the private `start.html` link printed in the terminal. Keep this file private: it contains the one-use URL for the selected trace.

![Performance Metrics Browser Window!](/doc/images/perfmetricsbrowser.png)

In case of stall sampling, for example:

    ```sh
     $ vtune-lite --stall-sampling --chrome-kernel-logging -o perfstall.csv ./testapp
    ```
To view the source stall analysis report, pass the metrics file to **vtune-lite-view**:

    ```sh
    vtune-lite-view -t testapp.1092793.pftrace -m ./perfstall.metrics.564289.csv
    ```

![Stall Statistics!](/doc/images/stallstatistics.png)

followed by source stall analysis report:

![Stall Report!](/doc/images/stallreport.png)

Please note that **-f <config>** is not needed for viewing stall sampling report.

Only the top 10 most expensive stalls of each type are reported by default. You can change the number of top expensive stalls of each type to report using **-n** option, for example:

    ```sh
    vtune-lite-view -t testapp.1092793.pftrace -m ./perfstall.metrics.564289.csv -n 5
    ```

If you just want to view only the .pftrace/.json trace, alternatively, you can open **https://ui.perfetto.dev/** in either Google Chrome or Microsoft Edge browser and load the .pftrace/.json file manually. **Do NOT use chrome://tracing/**! 

#### Query Trace Events

You can switch to SQL mode by typing ":" in the search box, write your SQL query statement(s) and then navigate to the events of interest from the query result, for example.

![Query Trace Events!](/doc/images/event_query.png)

Please refer to https://perfetto.dev/docs/ for more information.

## Usages and Options

### Host Level Zero and/or OpenCL Activities

To trace/profile Level Zero and/or OpenCL host activities, you need one or more of the following options:

--call-logging [-c]
--host-timing  [-h]
--chrome-call-logging

The **--call-logging [-c]** option traces Level Zero and/or OpenCL calls on the host:
![Host Call Logging!](/doc/images/call-trace.png)

The **--host-timing  [-h]** option outputs a Level Zero and/or OpenCL host call timing summary:
![Host Call Timing!](/doc/images/host-timing.png)

The **--chrome-call-logging** option generates a Level Zero and/or OpenCL host .pftrace event trace that can be viewed in **https://ui.perfetto.dev/**:
![Host Event Trace!](/doc/images/call-logging.png)


### Device and Kernel Activities

To trace/profile device and kernel activities, you need one or more of the following options:

--device-timing [-d]
--kernel-submission [-s]
--device-timeline [-t]
--chrome-kernel-logging
--chrome-device-logging
--chrome-no-thread-on-device
--chrome-no-engine-on-device

The **--device-timing [-d]** option outputs a timing summary of kernels and commands executed on the device:

![Device Timing With No Shape!](/doc/images/device-timing-with-no-shape.png)

In addition, it also outputs kernel information that helps to identify kernel performance issues that relate to occupancy caused by shared local memory usage and register spilling.

![Kernel Info With No Shape!](/doc/images/kernel-info-with-no-shape.png)

Here, the **"SLM Per Work Group"** shows the amount of shared local memory needed for each work group in bytes. This size can potentially affect occupancy.

The **"Private Memory Per Thread"** is the private memory allocated for each thread in bytes. A non-zero value indicates that one or more thread private variables are not in registers.

The **"Spill Memory Per Thread"** is the memory used for register spilled for each thread in bytes. A non-zero value indicates that one or more thread private variables are allocated in registers but are later spilled to memory.

The **"Register File Size Per Thread"** is the number of registers available to each thread. In case the Level Zero runtime is not up-to-date, this column may be shown as **"unknown"**.

In addition, the **"Compiled"** indicates the kernel compilation mode: just-in-time(JIT) or ahead-of-time(AOT).

By default, the kernel timing is summarized regardless of shapes. In case the kernel has different shapes, using **-v** along with **-d** is strongly recommended:

![Device Timing!](/doc/images/device-timing.png)

![Kernel Info!](/doc/images/kernel-info.png)

The **--kernel-submission [-s]** option outputs a time summary of kernels spent in queuing, submission and execution:
![Kernel Submissions!](/doc/images/kernel-submissions.png)

The **--device-timeline [-t]** option outputs timestamps of each kernel instance queuing, submission and execution start and execution end in text format while the application is running.

![Device Timeline Text!](/doc/images/device-timeline-text.png)

Both **--chrome-kernel-logging** and **--chrome-device-logging** create device event trace and store it in a .pftrace file. However, **--chrome-kernel-logging** also traces host-device interactions and dependencies in addition to device events.

Kernel Loggging:

![Kernel Logging!](/doc/images/kernel-logging.png)

Device Logging:

![Device Logging!](/doc/images/device-logging.png)

In case both **--chrome-kernel-logging** and **--chrome-device-logging** are present, **--chrome-kernel-logging** takes precedence.

### Output Format

By default the timeline trace is written as a Perfetto protobuf trace (**chrome_trace.pftrace** / **\<app\>.\<pid\>.pftrace**). Use **--output-format json** to emit a Chrome JSON trace (**.json**) instead:

```
vtune-lite --output-format json --chrome-kernel-logging <application>
```

> [!WARNING]
> JSON trace timestamps are epoch microseconds stored as floating point, which cannot keep nanosecond resolution. Back-to-back events may therefore appear to overlap in the timeline. vtune-lite prints a warning when **--output-format json** is selected; prefer the protobuf format unless your tooling requires JSON.

Both formats load in **https://ui.perfetto.dev/**, and **vtune-lite-view -t \<file\>** works with either extension. To convert a protobuf trace to JSON for tooling that still expects JSON, use Perfetto's **traceconv** (https://perfetto.dev/docs/quickstart/traceconv):

```
traceconv json <trace>.pftrace <trace>.json
```

> [!NOTE]
> Protobuf output requires vtune-lite built with Perfetto support (**BUILD_WITH_PERFETTO=ON**, the default). Without it, the timeline trace is always JSON and **--output-format** is not available.

### Include and Exclude Kernels

If you care about the performance of just a subset of kernels in an application, for example, kernels you are currently developing or optimizing, you can use the kernel inclusion and/or exclusion options **--include-kernels**, **--exclude-kernels**, **--include-kernels-file** and **--exclude-kernels-file** to instruct vtune-lite to profile and trace only the kernels of interest, reducing performance overhead and improving analysis efficiency.

**Examples:**

- include only kernels with names containing `matmul` or `conv`:
  ```
  --include-kernels matmul,conv
  ```
- exclude all kernels with names containing `test` or `debug`:
  ```
  --exclude-kernels test,debug
  ```

If both **--include-kernels** and **--exclude-kernels** are specified, **--include-kernels** takes precedence, in other words, the kernels excluded are excluded from the kernels included.

If a kernel is excluded from tracing, its execution time is not counted in the total device time.

### Specifying Kernel Names Containing Commas

If a kernel name contains a comma, wrap the name in double quotes to prevent the comma from being treated as a separator. This applies to both `--include-kernels` and `--exclude-kernels` options.

**Example:**
```
--exclude-kernels "foo,\"bar,with,comma\",baz"
```
This will exclude kernels with names containing `foo`, `bar,with,comma`, and `baz`.

You can also use this syntax in files passed to `--include-kernels-file` or `--exclude-kernels-file`.

### Toggling Device Thread, Level-Zero Engine and OpenCL Queue Collection On/Off

By default, device activities are profiled per thread, per Level-Zero engine and per OpenCL queue (if OpenCL profiling is enabled):

![Device Activities Per Thread and Per Level-Zero Engine and Per OpenCL Queue!](/doc/images/device-per-thread-per-engine.png)

This can potentially take a lot of screen space if a lot of threads use the device and/or multiple Level-Zero engines and/or OpenCL queues are utilized when the trace is viewed in a browser.

You can use **--chrome-no-thread-on-device** to suppress thread data:

![Device Activities Per Level-Zero Engine and Per OpenCL Queue!](/doc/images/device-per-engine.png)

or **--chrome-no-engine-on-device** to suppress engine and/or queue data:

![Device Activities Per Thread!](/doc/images/device-per-thread.png)

or both to suppress thread and engine and/or queue data at the same time:

![Device Activities!](/doc/images/device-no-thread-no-engine.png)

### Tile Activities in Implicit Scaling

In case of implicit scaling, the hardware partitions the load of each kernel and distributes portions to each tile. By default, the tool treats the whole device as a unit. To trace activities on each tile separately, you need to use **--separate-tiles** together with **--chrome-kernel-logging/--chrome-device-logging** options:

![Tile Activities Logging!](/doc/images/implicit-per-tile-kernel-logging.png)

or with **--device-timing [-d]** option:

![Tile Activities Timing!](/doc/images/implicit-per-tile-timing.png)

### Trace and Profile Layers above Level Zero/OpenCL

The **--chrome-mpi-logging** traces MPI activities

![MPI Logging!](/doc/images/mpi-logging.png)

The **--chrome-syclrt-logging** traces SYCL runtime activities.

The **--chrome-ur-logging** traces Unified Runtime (UR) activities. Unified Runtime is the implementation layer beneath the SYCL runtime (the modern successor to the SYCL Plugin Interface), so this option is primarily useful for Intel® GPU software stack developers.

The **--chrome-sycl-logging** traces both SYCL runtime and Unified Runtime activities. It is kept for backward compatibility and is equivalent to passing both **--chrome-syclrt-logging** and **--chrome-ur-logging**.

![SYCL Logging!](/doc/images/sycl-logging.png)

The **--chrome-ccl-logging** traces CCL runtime activities
![CCL Logging!](/doc/images/ccl_logging.png)

Similarly, one can use **--chrome-dnn-logging** for oneDNN.

The **--chrome-itt-logging** traces activities in applications instrumented using Intel® Instrumentation and Tracing Technology APIs

![ITT logging!](/doc/images/chrome_itt_logging.png)

To instrument your own code, see [doc/itt.md](/doc/itt.md). It lists the ITT calls vtune-lite records and how they show up in the trace.

The **--ccl-summary-report  [-r]** option outputs CCL call timing summary:
![CCL Call Timing!](/doc/images/ccl_summary_report.png)

If the application is a PyTorch workload, one or more options from **--chrome-mpi-logging**, **--chrome-ccl-logging** and **--chrome-dnn-logging** also enable PyTorch profiling (see [Profile PyTorch](#profile-pytorch) for more information).

### Trace Operating System Kernel and/or Device Driver Activities (Linux)

To trace operating system kernel and/or device driver activities, you must have root access and a [bpftrace](https://bpftrace.org) script as the argument to option **--chrome-kmd-logging**. The [script](/examples/kmdprobes/probes.bt) is a simple example.

The trace data for each operating system and/or GPU device driver event or function collected using bpftrace should be in the format of

**tid,event,timestamp,duration[,data]**

The **tid** is the kernel thread identifier; the **event** is the name of the event or function; the **timestamp** is the starting time of the event or function and the **duration** is the time duration of the event or function.

The **data** is optional. If it is present, it will be treated as a string argument of the **event** in the trace file. As an example, the [script](/examples/kmdprobes/probes_extra.bt) shows extra timestamp data of a probe.

The trace is stored in file **oskmd.json**.

The **--chrome-kmd-logging** can be used together with other options, for example, **--chrome-kernel-logging**, to trace user space and kernel space events at the same time, for example:

    ```sh
     $ vtune-lite --chrome-kmd-logging probes.bt --chrome-kernel-logging ./testapp
     ... ...

     [INFO] Timeline is stored in testapp.1092793.pftrace
     [INFO] KMD profiling data are stored in oskmd.json
    ```

To view events in both the user space and kernel space, you need to merge them into a single trace: 

    ```sh
     vtune-lite-mergetrace -o output.pftrace testapp.1092793.pftrace oskmd.json
    ```
 
![KMD Logging!](/doc/images/kmd-logging.png)

### Location of Output

By default, the host and device profile data are printed to the standard output, and if one or more of **--chrome-** options are present, the tracing data is written to a .pftrace file (or .json with **--output-format json**) in the current working directory.

Following flags can be used to control output destination:

#### Redirect Standard Output to File (--output or -o)
You can use the **--output [-o]** option to redirect the profiling data output to a file instead of the standard output, for example:
```sh
vtune-lite -d -o myapp_device_timing myapp
```
The device timing summary is written to file **myapp_device_timing.<pid>** instead of the standard output.

#### Output Tracing Data to A Flat Directory (--output-dir-path)
You can use the **--output-dir-path** option to specify a directory for the trace output file, for example:

```sh
vtune-lite --chrome-kernel-logging --output-dir-path /tmp/vtune-lite-result myapp
```

The output .pftrace trace file is written to **/tmp/vtune-lite-result** instead of the current working directory.

#### Output All Result Data to A Hierarchical Directory (--result-dir)
The **--result-dir** option creates a new directory if it does not exist and stores all profiling data files in the directory in a hierarchical manner.

> [!NOTE]
> If the given directory already exists and the directory is not empty, the new output files will be mixed with the existing files. To avoid this, please specify a new directory or make sure the exisitng directory is empty.

The output files are organized in a hierarchical manner with a sub-directory for each vtune-lite launcher and a sub-directory for each application process. The sub-directory is named with the pattern of **\<appname\>.\<pid\>**. For example, if the application name is **myapp** and the process id is 12345, the sub-directory is **myapp.12345**. This layout ensures that the output files are well organized and not mixed up.

> [!NOTE]
> The sub-directoy name may have a prefix of "rank_\<rank\>." if the application is an MPI application, where \<rank\> is the MPI rank number. For example, if the process with pid 12345 is rank 0, the sub-directory name is **rank_0.myapp.12345**.


Different profiling data is stored in different files. The table below shows the file name corresponding to the command line option(s):

| Options | File Name |
|---------------------|-----------|
| --chrome-*-logging (except --chrome-kmd-logging) | chrome_trace.pftrace (or chrome_trace.json with --output-format json) |
| -h | host_timing.txt |
| -d | device_timing.txt |
| -s | device_submission.txt |
| -c | call_logging.txt |
| --ccl-summary-report | ccl_summary_report.txt |
| -t | device_timeline.txt |
| -k/-q/--stall-sampling | metrics_<device_id>.csv and kernelinfo_<device_id>.csv |
| --stall-sampling | asm/<device_id>.<pid>.<kernel_id>.asm, asm/<device_id>.<pid>.<kernel_id>.bin |
| --chrome-kmd-logging | oskmd.json |

> [!NOTE]
> Metrics data files are stored under the application's process sub-directoy when query mode metric profiling is used, and under the vtune-lite launcher sub-directory when time-based or stall sampling mode metric profiling is used.

A metadata file is created under the vtune-lite launcher sub-directory with the name **run_config.json**, this file contains the configuration of the vtune-lite run, including the options used and the command line of the application.

> [!NOTE]
> The **--result-dir** option cannot be used together with **--output-dir-path** or **--output** option.

### Hardware Performance Metrics

Hardware performance metric counter can be profiled at the same time while host/device activities are profiled in the same run or they can be done in separate runs.

Please note that device timing is also enabled if hardware performance metric counter profiling is enabled. The device timing information guides you to the hot kernels so you know which kernel's performance counters are of most interest.

Please also note that FLAT device hierarchy is required for hardware metric profiling.

#### Selecting Metrics to Profile
The hardware performance metrics to profile can be selected by using the **--group [-g]** option to specify a predefined metric group or by using the **--metric-config** option to specify a custom metric configuration file with the metrics to profile. The predefined metric groups and the metrics in each group can be listed by **--metric-list** option.

See [Metric Config File Format](#metric-config-file-format) for details on how to create a custom metric configuration file.
When neither **--group [-g]** nor **--metric-config** is specified, the default metric group **ComputeBasic** is used.

#### Query Metrics for Each Kernel Instance

The **--metric-query [-q]** option enables metric query for each kernel instance.

   ```sh
   vtune-lite -q -o perfquery.csv myapp
   ```
Performance metrics data are stored in **perfquery.metrics.\<pid\>.csv** file, and the kernel names in **perfquery.kernelinfo.\<pid\>.csv** (see below). The metrics always go to files: without **-o** they are named after the application, as if **-o \<app\>.csv** were given (**myapp.metrics.\<pid\>.csv** and **myapp.kernelinfo.\<pid\>.csv**), in the **--output-dir-path** directory or the current directory if that is not given. An MPI rank's files have its rank after the pid. This holds for **--metric-sampling [-k]** and **--stall-sampling** too.

![Metric Query!](/doc/images/metric-query.png)

The report is split in two files in the same directory. The kernel info file (**kernelinfo** in place of **metrics** in the metrics file name) has one row per kernel, with its kernel info id and its full name, as the console shows it: the SIMD width, the group count and the group size of a compute kernel, the size in bytes of a memory command. A kernel launched with another group count (or a memory command of another size) is another kernel here, with its own row:

```sh
KernelInfoId, Kernel
1, "GEMM[SIMD32 {8192; 1; 1} {128; 1; 1}]"
2, "GEMM[SIMD32 {4096; 1; 1} {128; 1; 1}]"
```

The metrics file has the metric data, one row per kernel instance, led by the instance's global instance id and its kernel info id:

```sh
GlobalInstanceId, KernelInfoId, GpuTime[ns], GpuCoreClocks[cycles], AvgGpuCoreFrequencyMHz[MHz], XVE_ACTIVE[%], XVE_STALL[%]
4, 1, 41360937, 74196135, 1793, 82.172699, 17.319138
5, 1, 41425831, 74306291, 1794, 82.201385, 17.290176
6, 2, 20734417, 37193307, 1793, 81.921303, 17.587211
```

| Column | Meaning |
|--------|---------|
| GlobalInstanceId | Uniquely identifies a kernel dispatch on a device in the process |
| KernelInfoId | The kernel, as in the kernel info file. A kernel launched through Level Zero and through OpenCL has two. Unique in the file, also across its devices and the application's processes |

By default, counters in **ComputeBasic** metric group are profiled. You can use the **--group [-g]** option to specify a different group. All available metric groups can be listed by **--metric-list** option.

#### Sample Metrics in Time-based Mode

Different from the **--metric-query [-q]** option, the **--metric-sampling [-k]** option profiles hardware metrics in time-based sampling mode.

   ```sh
   vtune-lite -k -o perfmetrics.csv myapp
   ```
Performance metrics data are stored in **perfmetrics.metrics.\<pid\>.csv** and **perfmetrics.kernelinfo.\<pid\>.csv** files.

![Metric Sampling!](/doc/images/metric-sampling.png)

The report has the same format as the **--metric-query [-q]** one, with one row per sample in the metrics file:

```sh
GlobalInstanceId, KernelInfoId, GpuTime[ns], GpuCoreClocks[cycles], AvgGpuCoreFrequencyMHz[MHz], XVE_ACTIVE[%], XVE_STALL[%]
1, 2, 26666, 31998, 1199, 99.906242, 0.000000
1, 2, 26666, 31998, 1199, 90.833801, 0.000000
1, 2, 26666, 31998, 1199, 0.000000, 0.000000
```

With **--idle-sampling**, samples taken between kernels belong to a kernel named **"NoKernel"** in the kernel info file, with kernel info id 0, which no real kernel has; each gap has its own global instance id.

For kernels that take a short time, you may find that the default sampling rate is not high enough and the sampling rate or the sampling interval needs to be adjusted using **--sampling-interval [-i]** option, for example:

   ```sh
   vtune-lite -k -i 20 -o perfmetrics.csv myapp
   ```

By default, counters in **ComputeBasic** metric group are profiled. You can use the **--group [-g]** option to specify a different group. All available metric groups can be listed by **--metric-list** option.

The **--metric-sampling [-k]** option alone samples all devices, but it can be used together with the **--devices-to-sample** option to sample only specific devices. The devices are given in a comma-separated list of integer identifiers as reported by **--device-list**. Those identifiers that do not match actual devices will be ignored. In the event that no valid or existent device is specified, no sampling will be performed at all.

#### Sample Stalls at Instruction Level

The **--stall-sampling** option works on Intel® Data Center GPU Max Series and later products. It samples the Level Zero kernels and, with **--opencl**, the OpenCL GPU kernels of the application. An OpenCL kernel's samples are attributed through its program's device binary (for an ahead-of-time program built for several targets, the zebin built for exactly the device), so those of a kernel whose program has no such binary are dropped, and a warning says why. The kernel filters (**--include-kernels**, **--exclude-kernels** and their **-file** forms) apply to Level Zero kernels only. With several Intel GPUs, OpenCL devices are matched to Level Zero's in the order the two runtimes list them.

The report is split in two files as for **--metric-query [-q]**. The kernel info file has one row per kernel, with the pid of the process, its kernel id and its name:

```sh
Pid, KernelId, Kernel
3315113, 120, "GEMM"
```

The metrics file has the stall data, one row per sampled instruction, each led by the pid and kernel id of its kernel:

```sh
Pid, KernelId, Source, Offset, Instruction, Dependency, Active[Events], ControlStall[Events], SbidStall[Events]
3315113, 120, "gemm.cl:12", 0x00000080, "(W) and (1|M0) r127.0<1>:ud r0.0<0;1,0>:ud 0xFFFFFFC0:ud {$0.src}", "NA", 0, 2, 0
3315113, 120, "gemm.cl:17:41", 0x000001b8, "(W) macl (1|M0) r22.0<1>:d r3.8<0;1,0>:d r4.4<0;1,0>:d {Compacted}", "0x000001a8 (gemm.cl:17:34): (W) mul (1|M0) acc0.0<1>:d r3.8<0;1,0>:d r4.8<0;1,0>:uw {I@1}", 4, 0, 3
```

| Column | Meaning |
|--------|---------|
| Pid, KernelId | The kernel of the row, as in the kernel info file. They also name the kernel's `<device>.<pid>.<kernel id>.asm` file |
| Source | Source location of the instruction, as `<file>:<line>[:<column>]`, or `NA` where the module carries no line information |
| Offset | Offset of the instruction from the start of the kernel's code |
| Instruction | The instruction the sample landed on, or `unknown` where the kernel could not be disassembled |
| Dependency | The instructions the stalled instruction depends on, each as `<offset>[ (<source>)][: <instruction>]` and joined by ` \| `, or `NA` where none is known |
| the rest | One column per stall type, counting the sampled events of that type at this instruction. `Active[Events]` counts executing rather than stalling |

The Dependency column comes from a whole-kernel dependency analysis, done after the application exits, whose time grows faster than the kernel's size: seconds for a few thousand instructions, minutes past ten thousand. vtune-lite names each kernel as it disassembles it, so a long post-processing step shows which kernel it is on. With **--skip-def-analysis** the analysis is skipped: the rows keep their Source and Instruction, and Dependency is `NA` for every row, so it no longer tells a skipped analysis from an instruction with no known producer. The `.asm` file of each kernel that was disassembled then says so in its defs section: `// Not computed: disabled with --skip-def-analysis` (a kernel IGA could not disassemble has `// None` there, as without the option). The option works the same with **--capture-assembly**.

The full disassembly of each sampled kernel is written alongside the report, one `<device id>.<pid>.<kernel id>.asm` file per kernel (the `Pid` and `KernelId` of its kernel info row). With **--result-dir** the files go in the result directory's `asm` subdirectory. Otherwise they go in an `asm.<pid>` directory (`asm.<pid>.<rank>` for an MPI rank) in the directory of the **-o** file; when **-o** names no directory, that directory is **--output-dir-path**, or the current directory if that is not given either.

Beside each `.asm` file is a `.bin` file of the same name: the binary of the GPU module the kernel is in, as the driver returned it (for an OpenCL program built ahead of time for several targets, the device's zebin taken from it). For a kernel built with **-g** it holds the debug information (DWARF), where a viewer finds the full paths of the kernel's source files. A module keeps the code and the debug information of all its kernels together, so the file is the whole module. When several kernels of one module are sampled, their `.bin` files are one file under several names (hard links), so the module takes disk space once: `0.12.120.bin` and `0.12.122.bin` are the same file when kernels 120 and 122 are in one module. Where the file system has no hard links, each is a full copy. Copying the result directory with `cp -a`, `rsync -H` or `tar` keeps the links, and other tools make full copies.

For kernels that take a short time, you may find that the default sampling rate is not high enough and the sampling rate or the sampling interval needs to be adjusted using **--sampling-interval [-i]** option.

#### Capture Kernel Assembly

With **--metric-query [-q]** or **--metric-sampling [-k]**, the **--capture-assembly** option writes the assembly of every Level Zero kernel the application creates, and with **--opencl** of every OpenCL GPU kernel it creates (`clCreateKernel`, `clCreateKernelsInProgram`), one file per kernel, to an **asm** directory beside the other output (`asm.<pid>[.<rank>]` in the current or **--output-dir-path** directory, or **asm** under the vtune-lite launcher sub-directory of the **--result-dir** directory):

```sh
$ vtune-lite -q --capture-assembly ./testapp
```

A file named `<device_id>.<pid>.<kernel_id>.asm` holds the assembly instructions of the kernel, the source locations of its instructions (if the kernel is compiled with **-g**) and, unless **--skip-def-analysis** is given, the instructions each instruction depends on, the same as the files **--stall-sampling** writes for the sampled kernels. Each `.asm` file has its kernel's `.bin` file beside it, as described above for **--stall-sampling**. Level Zero kernels filtered out by **--include-kernels**/**--exclude-kernels** are not captured. An OpenCL kernel is captured from its program's device binary. For an ahead-of-time program built for several targets (an ocloc fat binary) that is the zebin built for exactly the device, so a kernel is not captured when the fat binary has none (the runtime may still run a member built for a compatible device, which is not used), nor when its program's binary cannot be read or saved; a warning names the device or the error. Kernels are disassembled by vtune-lite after the application exits, which needs the **libiga64** library of the Intel® Graphics Compiler. **--capture-assembly** is implied by **--stall-sampling**, which writes the assembly of the sampled kernels.

#### Sample Metrics of MPI Ranks

If the workload is an MPI application, sampling multiple ranks running on the same node with **-k** or **--stall-sampling** is usually unnecessary. You can use option **--ranks-to-sample** to specify which rank/ranks to sample. If the workload has 8 ranks running on 2 nodes with 4 ranks each, for example, you can sample rank #0 on one node and rank #4 on the other node:

   ```sh
   mpiexec -n 8 -ppn 4 vtune-lite -k -o perfmetrics.csv --ranks-to-sample 0,4 <app>
   ```

#### Metric Config File Format

The file given to **--metric-config** is a plain-text file that selects the hardware metrics to collect. It can select a **predefined** metric group (the same groups as **--group [-g]** and **--metric-list**), or **programmable** metrics, which are created from metric templates with the parameter values you choose. A complete example is in [metric_config.txt](/examples/metricconfig/metric_config.txt), and **--gen-metric-config** writes a template with everything your device supports (see [Generate a Metric Config File Template](#generate-a-metric-config-file-template)).

##### Syntax

The file is line-based, with one item per line:

| Line | Meaning |
| ---- | ------- |
| `<name>{` | Opens a node named **<name>**. Nodes nest. |
| `}` | Closes the innermost open node. |
| `<key>=<value>` | Sets an attribute of the innermost open node. Spaces around **=** are ignored. |
| `# text` | Comment. Text from **#** to the end of the line is ignored, also after a value. |
| (empty) | Ignored. |

Names and keys cannot be empty and cannot contain spaces or any of **{ } = # ' [ ]**. A value is one of:

| Value | Example | Notes |
| ----- | ------- | ----- |
| Boolean | `true`, `false` | |
| Unsigned integer | `2` | Decimal digits only. |
| Decimal number | `0.5` | Any value containing **.** |
| Range list | `[0,1,2,10:19]`, `[0:16:4]` | Comma-separated items: **v** (one value), **first:last** (every value in between) or **first:last:step**. Items must be ascending and must not overlap. **[0:9:4]** is 0, 4 and 8. |

##### Structure

```txt
predefined{                      # optional, at most once
    <group name>{                # a predefined metric group, as listed by --metric-list
        enable=<true|false>      # optional, false if missing
    }
    ...
}
programmable{                    # optional, at most once
    <programmable name>{         # a programmable metric, as listed by --gen-metric-config
        enable=<true|false>      # optional, false if missing
        parameters{              # optional; parameters not listed keep their default value
            <parameter>=<value>
            ...
        }
    }
    ...
}
```

* At least one of **predefined** and **programmable** must be present, and each name can appear only once in its node.
* Only entries with **enable=true** are collected.
* Only one metric group can be collected in a run. Enable either exactly one predefined group, or any number of programmable metrics, which are collected together as one group. A group given with **--group [-g]** counts as well, so **-g** is normally not combined with **--metric-config**. Entries a device does not support are skipped (see [Validation](#validation)), so the rule applies to what is left on each device. If the driver cannot fit all enabled programmable metrics into one group, because they need conflicting hardware resources, the run fails as well; enable fewer metrics.
* A parameter value must match the type of the parameter: an unsigned integer for integer parameters, a decimal number (or an integer) for decimal parameters, and **true**/**false** for boolean parameters.
* A parameter value must be one of the valid values of the parameter on the device. The template lists them in a **# Valid values:** comment, e.g. **0:11,16:31** means 0 to 11 and 16 to 31. If the device reports no valid values for a parameter, the value is passed to the driver, which checks it.
* At most one parameter of a programmable metric can be a range list. The metric is created once for every value in the list, so **Disaggregation=[0:3]** creates the metrics of XeCore 0, 1, 2 and 3.

The examples below use the names and valid values of an Intel® Arc™ B-Series GPU (BMG G31, device ID 0xE221). Other GPUs, and even other boards of the same model (the available XeCores differ), can differ: use **--gen-metric-config** to get the list for your device.

Example selecting a predefined metric group:

```txt
predefined{
    ComputeBasic{
        # Supported sampling types: event_based,time_based
        enable=true
    }
    MemoryProfile{
        # Supported sampling types: event_based,time_based
        enable=false
    }
}
```

Only **ComputeBasic** is collected. The **# Supported sampling types** comment written by **--gen-metric-config** tells whether the group can be used with **--metric-query [-q]** (event_based) and/or **--metric-sampling [-k]** (time_based).

Example selecting programmable metrics:

```txt
programmable{
    XVE_INST_EXECUTED_SEND_ALL{
        # Supported sampling types: event_based,time_based
        enable=true
        parameters{
            # Valid values: 0:11,16:31
            Disaggregation=2
            # Valid values: 1
            Normalization_average=1
        }
    }
    XVE_INST_EXECUTED_CONTROL_ALL{
        # Supported sampling types: event_based,time_based
        enable=false
        parameters{
            # Valid values: 0:11,16:31
            Disaggregation=[0,1,2,16:19]
            # Valid values: 1
            Normalization_average=1
        }
    }
}
```

The first programmable metric selects normalized average disaggregation for XeCore 2 and produces the metric XVE_INST_EXECUTED_SEND_ALL_XECORE2_AVERAGE.
The second one is not enabled. If it were, it would select XeCore 0, 1, 2 and 16 to 19, and produce XVE_INST_EXECUTED_CONTROL_ALL_XECORE0_AVERAGE, XVE_INST_EXECUTED_CONTROL_ALL_XECORE1_AVERAGE, XVE_INST_EXECUTED_CONTROL_ALL_XECORE2_AVERAGE, XVE_INST_EXECUTED_CONTROL_ALL_XECORE16_AVERAGE, ..., XVE_INST_EXECUTED_CONTROL_ALL_XECORE19_AVERAGE.

##### Validation

The file is checked before the application starts. If it is invalid, vtune-lite prints the file name, the line and the reason, and exits with a non-zero status without running the application, for example:

```sh
$ vtune-lite -k --metric-config my_metrics.txt ./testapp
[ERROR] Invalid metric configuration file: my_metrics.txt:7: invalid range list '[0:5,3]' for 'Disaggregation' (expected e.g. [0,2,4:8] or [0:16:4], ascending and not overlapping)
```

The checks before the application starts cover the syntax and the structure described above: unknown or duplicate nodes, unknown attributes, an **enable** that is not **true**/**false**, unsupported parameter values (strings or negative integers), more than one range list in a metric, and a file in which nothing is enabled (unless a group is given with **--group [-g]**).

When the metric groups are created on each device, vtune-lite also checks that every parameter exists and that every parameter value is valid on the device, and reports the parameter and the value otherwise. A predefined group or programmable metric that does not exist on a device, or does not support the sampling type of the run, is skipped with a warning, so one file can be used on different devices. Then exactly one metric group must be left: if nothing is left, or more than one group is, vtune-lite reports an error naming the groups.

##### Generate a Metric Config File Template

Use the **--gen-metric-config <filename>** option to generate a metric configuration file template with all supported predefined and programmable metrics. You can then edit the generated file to enable the desired metrics for collection.

If the device has more than one programmable metric with the same name but different parameters, the template names the additional ones **<name>_<id>**. Such names are valid only for the vtune-lite build that generated the template.

#### Analyze Performance Metrics

Once you have the hardware performance metrics data collected, you can use **vtune-lite-view** to analyze and view the metrics if **--chrome-kernel-logging** or **--chrome-device-logging** was used (see [View](#view)). Alternatively, you can use the **vtune-lite-perfmetrics** command to view and analyze the metrics with more flexibility and control. Plus, it allows you to analyze and view performance metrics in case that **--chrome-kernel-logging** or **--chrome-device-logging** was absent. This section focuses on the usage of this command.

##### List Contents of the Metric Data File

The first step is to inspect the contents of the metric data file using **-l** or **--list** option. 

   ```sh
   vtune-lite-perfmetrics -l perfmetrics.12345.csv
   ```

This shows the device, metrics and kernels profiled:

```sh
Device 0
    Metric
        GpuTime[ns]
        GpuCoreClocks[cycles]
        AvgGpuCoreFrequencyMHz[MHz]
        GpuSliceClocksCount[events]
        AvgGpuSliceFrequencyMHz[MHz]
        L3_BYTE_READ[bytes]
        L3_BYTE_WRITE[bytes]
        GPU_MEMORY_BYTE_READ[bytes]
        GPU_MEMORY_BYTE_WRITE[bytes]
        XVE_ACTIVE[%]
        XVE_STALL[%]
        XVE_BUSY[events]
        XVE_THREADS_OCCUPANCY_ALL[%]
        XVE_COMPUTE_THREAD_COUNT[threads]
        XVE_ATOMIC_ACCESS_COUNT[messages]
        XVE_BARRIER_MESSAGE_COUNT[messages]
        XVE_INST_EXECUTED_ALU0_ALL[events]
        XVE_INST_EXECUTED_ALU1_ALL[events]
        XVE_INST_EXECUTED_XMX_ALL[events]
        XVE_INST_EXECUTED_SEND_ALL[events]
        XVE_INST_EXECUTED_CONTROL_ALL[events]
        XVE_PIPE_ALU0_AND_ALU1_ACTIVE[%]
        XVE_PIPE_ALU0_AND_XMX_ACTIVE[%]
        XVE_INST_EXECUTED_ALU0_ALL_UTILIZATION[%]
        XVE_INST_EXECUTED_ALU1_ALL_UTILIZATION[%]
        XVE_INST_EXECUTED_SEND_ALL_UTILIZATION[%]
        XVE_INST_EXECUTED_CONTROL_ALL_UTILIZATION[%]
        XVE_INST_EXECUTED_XMX_ALL_UTILIZATION[%]
        QueryBeginTime[ns]
        CoreFrequencyMHz[MHz]
        XveSliceFrequencyMHz[MHz]
        ReportReason
        ContextIdValid
        ContextId
        SourceId
        StreamMarker
    Kernel, Number of Instances
        "main::{lambda(auto:1)#1}[SIMD32 {8192; 1; 1} {128; 1; 1}]", 1
        "main::{lambda(auto:1)#2}[SIMD32 {8192; 1; 1} {128; 1; 1}]", 1
        "main::{lambda(auto:1)#3}[SIMD32 {8192; 1; 1} {128; 1; 1}]", 1
        "main::{lambda(auto:1)#4}[SIMD32 {4096; 1; 1} {256; 1; 1}]", 5
        "main::{lambda(auto:1)#5}[SIMD32 {4096; 1; 1} {256; 1; 1}]", 5
        "main::{lambda(auto:1)#6}[SIMD32 {4096; 1; 1} {256; 1; 1}]", 5
        "main::{lambda(auto:1)#7}[SIMD32 {2048; 1; 1} {512; 1; 1}]", 5
```

The **Device** is the device on which the metrics are sampled. In this example output, the device is 0. If multiple devices are used and sampled, multiple sections of **Device** will be present.

The **Metric** section shows the metrics collected on the device, and the **Kernel, Number of Instances** section lists each kernel with its number of sampled instances. An instance is one kernel execution sampled on the device. For example, the kernel "main::{lambda(auto:1)#4}[SIMD32 {4096; 1; 1} {256; 1; 1}]" having 5 instances means the 5 executions of the kernel are sampled. Please note that the number of instances of a kernel here may be less than the total number of executions or submissions of the kernel in the application, especially when the kernel is short and/or sampling interval is large.

The number of instances is not applicable to stall sampling metric data:

```sh
Device 0
    Metric
        Active[Events]
        ControlStall[Events]
        PipeStall[Events]
        SendStall[Events]
        DistStall[Events]
        SbidStall[Events]
        SyncStall[Events]
        InstrFetchStall[Events]
        OtherStall[Events]
    Kernel
        "main::{lambda(auto:1)#1}"
        "main::{lambda(auto:1)#2}"
        "main::{lambda(auto:1)#3}"
        "main::{lambda(auto:1)#5}"
        "main::{lambda(auto:1)#6}"
        "main::{lambda(auto:1)#7}"
        "main::{lambda(auto:1)#4}"
```

You can also use the **-o** option to redirect the output to a text file for later reference:

   ```sh
   vtune-lite-perfmetrics -l -o contents.txt perfmetrics.12345.csv
   ```

##### Analyze Kernel Performance Metrics

Once you have the knowledge of the device, the metrics and the kernels in the metric data file, you can run the same script to analyze specific performance metrics of a specific instance of a specific kernel, all instances of a specific kernel or all instances of all kernels executed on a specific device. The performance chart will be stored in a PDF file. 

   ```sh
   vtune-lite-perfmetrics -d 0 -k "main::{lambda(auto:1)#4}[SIMD32 {4096; 1; 1} {256; 1; 1}]" -i 2 -m "XVE_STALL[%],XVE_INST_EXECUTED_ALU0_ALL_UTILIZATION[%],XVE_INST_EXECUTED_ALU1_ALL_UTILIZATION[%],XVE_INST_EXECUTED_SEND_ALL_UTILIZATION[%],XVE_INST_EXECUTED_CONTROL_ALL_UTILIZATION[%],XVE_INST_EXECUTED_XMX_ALL_UTILIZATION[%]" -y "Utilization and Stall (%)" -t "Utilization and Stall" -o perfchart.pdf perfmetrics.12345.csv
   ```

This command plots a chart of XVE stall and function unit utilizations for the **second** instance of kernel **"main::{lambda(auto:1)#4}[SIMD32 {4096; 1; 1} {256; 1; 1}]"** profiled on device **0** and stores the chart in file **perfchart.pdf**.

![Analyze Kernel Performance Metrics!](/doc/images/perfchart.png)

If the instance is 0, all 5 instances of the kernel **"main::{lambda(auto:1)#4}[SIMD32 {4096; 1; 1} {256; 1; 1}]"** are analyzed.

   ```sh
   vtune-lite-perfmetrics -d 0 -k "main::{lambda(auto:1)#4}[SIMD32 {4096; 1; 1} {256; 1; 1}]" -i 0 -m "XVE_STALL[%],XVE_INST_EXECUTED_ALU0_ALL_UTILIZATION[%],XVE_INST_EXECUTED_ALU1_ALL_UTILIZATION[%],XVE_INST_EXECUTED_SEND_ALL_UTILIZATION[%],XVE_INST_EXECUTED_CONTROL_ALL_UTILIZATION[%],XVE_INST_EXECUTED_XMX_ALL_UTILIZATION[%]" -y "Utilization and Stall (%)" -t "Utilization and Stall" -o perfchart.pdf perfmetrics.12345.csv

   ```

If **-k** option is not present and instance is 0, all instances of all kernels are analyzed.

   ```sh
   vtune-lite-perfmetrics -d 0 -i 0 -m "XVE_STALL[%],XVE_INST_EXECUTED_ALU0_ALL_UTILIZATION[%],XVE_INST_EXECUTED_ALU1_ALL_UTILIZATION[%],XVE_INST_EXECUTED_SEND_ALL_UTILIZATION[%],XVE_INST_EXECUTED_CONTROL_ALL_UTILIZATION[%],XVE_INST_EXECUTED_XMX_ALL_UTILIZATION[%]" -y "Utilization and Stall (%)" -t "Utilization and Stall" -o perfchart.pdf perfmetrics.12345.csv

   ```

The **-m** option can be repeated multiple times to analyze multiple sets of metrics at the same time, for example:

   ```sh
   vtune-lite-perfmetrics -d 0 -k "main::{lambda(auto:1)#4}[SIMD32 {4096; 1; 1} {256; 1; 1}]" -i 2 -m "XVE_STALL[%],XVE_INST_EXECUTED_ALU0_ALL_UTILIZATION[%],XVE_INST_EXECUTED_ALU1_ALL_UTILIZATION[%],XVE_INST_EXECUTED_SEND_ALL_UTILIZATION[%],XVE_INST_EXECUTED_CONTROL_ALL_UTILIZATION[%],XVE_INST_EXECUTED_XMX_ALL_UTILIZATION[%]" -y "Utilization and Stall (%)" -m "L3_BYTE_READ[bytes],L3_BYTE_WRITE[bytes]" -y "L3 Cache Read/Write (bytes)" -o perfchart.pdf perfmetrics.12345.csv
   ```

![Analyze Multiple Performance Metric Sets!](/doc/images/perfchart-multi-sets.png)

Instead of typing the command options in every run, you can store the options in a text configuration file and use the **-f** or **--config** option to read the options from the file. For example, the command options above can be stored in a **myconfig.txt**:

   ```sh
   vtune-lite-perfmetrics -f myconfig.txt -o perfchart.pdf perfmetrics.12345.csv
   ```

Please note that the input file cannot be present in the command option configuration file.

You can also use the **-b** option together with one or more **-m** options to get throughput data.

![Analyze Multiple Performance Metric Sets and Throughputs!](/doc/images/throughput.png)

If the input metric data file has stall sampling events collected using **--stall-sampling** option, the chart generated shows stall events and instruction offsets.

![Analyze Stall Metrics!](/doc/images/stallchart.png)

From this chart, we can easily see that the most stalls are **SbidStalls** at instruction **0x000001b8**. To reduce or eliminate the stalls, we need to analyze the stalls at instruction level to find out the cause of the stalls.

###### Use Pre-configured Options #####

A pre-configured option file **metrics/config/ComputeBasic.txt** for **ComputeBasic** (the default metric group) on PVC is provided. You can use it as it is:

   ```sh
   vtune-lite-perfmetrics -f config/pvc/ComputeBasic.txt -o perfchart.pdf perfmetrics.12345.csv
   ```

Or you can customize it to create your own recipes. 

You may also want to create configurations for other metric groups and/or devices.

##### Analyze Stalls at Instruction Level

Stalls are pinpointed to exact instructions without any extra setup. If you want to pinpoint to the source lines and source files as well, use the compiler option **-g**, for example:

    ```sh
    icpx -fsycl -g -O2 -o mytest mytest.cpp
    ````

Note that specifying **-g** may lower the default optimization level to **-O0**, so also specify the desired optimization level, for example **-O2**.

After you run vtune-lite using **--stall-sampling**, you can run the same script to analyze stalls:

    ```sh
     vtune-lite-perfmetrics -k "main::{lambda(auto:1)#3}" -o stallchart.pdf ./stallmetrics.56789.csv
    ```

In addition to the stall statistics chart, a stall analysis report is also generated. The report shows not only the instruction and the location (instruction offset, and source file and line if available) of each stall, but also the instruction and the location if available that causes the stall.

The stall analysis report can also be stored in a text file if you prefer:


    ```sh
     vtune-lite-perfmetrics -k "main::{lambda(auto:1)#3}" -o stallchart.pdf -r stallreport.txt ./stallmetrics.56789.csv
    ```

##### View Kernel Performance Metrics in a Browser

If you use **-k** or **-q** or **--stall-sampling** option together with **--chrome-kernel-logging** or **--chrome-device-logging** option, you can use **vtune-lite-perfmetrics** to view metrics in a browser.  
    
    ```sh
     $ vtune-lite -k --chrome-kernel-logging -o perf.csv ./testapp
     ... ...

     [INFO] Log is stored in perf.1092793.csv
     [INFO] Timeline is stored in testapp.1092793.pftrace
     [INFO] Device metrics are stored in perf.metrics.1092768.csv
    ```

The performance metrics are stored in file **perf.metrics.1092768.csv** and the event trace is stored in the .pftrace file. 

Run **vtune-lite-perfmetrics** in a shell window with **-q** option, for example:

    ```sh
     $ vtune-lite-perfmetrics -q -m "XVE_STALL[%],XVE_INST_EXECUTED_ALU0_ALL_UTILIZATION[%],XVE_INST_EXECUTED_ALU1_ALL_UTILIZATION[%],XVE_INST_EXECUTED_SEND_ALL_UTILIZATION[%],
     XVE_INST_EXECUTED_CONTROL_ALL_UTILIZATION[%],XVE_INST_EXECUTED_XMX_ALL_UTILIZATION[%]" -y "Stall and Utilizations" -t "Stall and Utilizations" ./perf.metrics.1092768.csv
    ```

The **-q** (`--http`) option keeps old HTTP links working by redirecting them to HTTPS on the same `localhost:8000` port. Only the redirect is sent over HTTP; the report is served over TLS.

Use **-p** (`--https`) for HTTPS only. Both modes use the same [localhost certificate](#view), and neither is needed for file-only reports.
    
Now load the event trace .pftrace file into https://ui.perfetto.dev:

![Performance Metrics Through Event Trace!](/doc/images/perfmetricstrace.png)
    
Once you click the link next to **metrics:** in the **"Arguments"**, another browser window is opened:

![Performance Metrics Browser Window!](/doc/images/perfmetricsbrowser.png)

The metrics shown in the browser are the metrics passed to the **-m** option when you start **vtune-lite-perfmetrics**. If you stop and restart **vtune-lite-perfmetrics** with a different set of metrics passed to **-m** option, for example:

    ```sh
     $ vtune-lite-perfmetrics -p -m "L3_BYTE_READ[bytes],L3_BYTE_WRITE[bytes]" -y "Bytes" -t "L3 Traffic" ./grfbasic.metrics.1092768.csv
    ```

Refreshing the same link will show the new metrics:

![Performance Metrics Browser Window #2!](/doc/images/perfmetricsbrowser2.png)

In case of stall sampling, for example:

    ```sh
     $ vtune-lite --stall-sampling --chrome-kernel-logging -o perfstall.csv ./testapp
    ```

The **-m** option is not required for **vtune-lite-perfmetrics**:

    ```sh
    vtune-lite-perfmetrics -p ./perfstall.metrics.564289.csv -t "XVE Stall Statistics and Report"
    ```

Refreshing the same link will show stall statistics by type and instruction address:

![Stall Statistics!](/doc/images/stallstatistics.png)

followed by source stall analysis report:

![Stall Report!](/doc/images/stallreport.png)

## Activate and Deactivate Tracing and Profiling at Runtime

By default, the application is traced/profiled from the start to the end. In certain cases, however, it is more efficient and desirable to
dynamically activate and deactivate tracing at runtime. 

There are 2 ways to control tracing/processing at runtime: temporal or out-of-application control and spatial or in-application control. 

If both temporal or out-of-application control and spatial or in-application control are used, temporal or out-of-application control takes precedence.

### Temporal or Out-of-Application Control (Linux Only)

The temporal or out-of-application control runs control commands in a separate process to pause/resume/stop tracing/profiling. It does not require any application code change.

By default, a vtune-lite session is unnamed. To use temporal or out-of-application control, you have to name the vtune-lite session using the **--session** option. The name must be an alphanumeric string.

```sh
vtune-lite --chrome-call-logging --chrome-kernel-logging --session mysession1 --start-paused <application> [args]
```

The optional **--start-paused** flag pauses tracing/profiling of the application when it starts. Later, when it is time to trace/profile the execution, you can run the following command in a different terminal:

```sh
vtune-lite --resume mysession1
```

to resume tracing/profiling.

Once you have the execution of interest traced/profiled, you can run

```sh
vtune-lite --pause mysession1
```

to pause tracing/profiling.

You can pause and resume multiple times. When all the executions of interest are traced/profiled, you can run command

```sh
vtune-lite --stop mysession1
```

to stop tracing/profiling. 

Once a session is stopped, it can no longer be resumed or paused.

A session may have more than one process and the pause/resume/stop command simultaneously controls all processes in the same session.

### Spatial or In-Application Control (Linux and Windows)

The spatial or in-application control requies application code changes with pause/resume functions/statements added. Inside the application, you can resume/pause tracing/profiling by setting/unsetting environment variable **"VTUNE_LITE_ENABLE_COLLECTION"**:

```cpp
// activate tracing
setenv("VTUNE_LITE_ENABLE_COLLECTION", "1", 1);
// tracing is now activated

......

// deactivate tracing
setenv("VTUNE_LITE_ENABLE_COLLECTION", "0", 1);
// tracing is now deactivated
```

To use spatial or in-application control, You have to start vtune-lite with **--start-paused** (or the deprecated **--conditional-collection**), for example:

```sh
vtune-lite --chrome-call-logging --chrome-kernel-logging --start-paused <application> [args]
```

Events in the code region between **setenv("VTUNE_LITE_ENABLE_COLLECTION", "1", 1)** and **setenv("VTUNE_LITE_ENABLE_COLLECTION", "0", 1)** are collected. Any event outside this region is ignored.

You can also use __itt_pause() and __itt_resume() APIs to pause and resume collection:

```cpp
__itt_pause();
// tracing is now deactivated

......

__itt_resume();
// tracing is now activated
```

If both environment variable **VTUNE_LITE_ENABLE_COLLECTION** and **__itt_pause()/__itt_resume()** are present, **__itt_pause()/__itt_resume()** takes precedence. The other ITT calls vtune-lite records are listed in [doc/itt.md](/doc/itt.md).

Collection is disabled by default when the application is started (you have to use **--start-paused** to enable in-application control). However, you can set **VTUNE_LITE_ENABLE_COLLECTION** to 1 when vtune-lite is started to enable collection at the beginning, for example:

```sh
VTUNE_LITE_ENABLE_COLLECTION=1 vtune-lite --chrome-call-logging --chrome-kernel-logging --start-paused <application> [args]
```

If **--start-paused** option is not specified, VTUNE_LITE_ENABLE_COLLECTION settings or __itt_pause()/__itt_resume() calls have **no** effect and the application is traced/profiled from the start to the end.

## Profile OpenMP Workloads

### Run Profiling

To profile an OpenMP workload, just enable OpenMP logging as follows:

```sh
vtune-lite --chrome-omp-logging <application>
```

The trace result is written to a trace file `<application>.<process_id>.pftrace` (or `.json` with **--output-format json**).

### View Traces

The trace result shows timelines of OpenMP activities or events that each OpenMP
thread participates. Such activities include `parallel`/`teams` regions, task
regions, synchronizations, work-sharing loops, etc.
For example, the following trace collected from an OpenMP matrix multiplication
application shows the timelines of parallel regions on the primary thread,
implicit tasks invoked by each thread in the team, and barrier synchronizations
implied at the end of each parallel region. It also shows each implicit task
executing loop iterations statically assigned to it.

![OpenMP Logging](/doc/images/omp-logging.png)

## Profile MPI Workloads

### Run Profiling

To profile an MPI workload, you need to launch the tool on each rank, for example:

```sh
mpiexec <options> vtune-lite ...
```

You can also do selective rank profiling by launching the tool only on the ranks of interest.

The result trace file has the rank id embedded as **<application>.<pid>.<rank>.pftrace**.

### Extended Support for Intel® MPI

With Intel® MPI version 2021.15 and above, extra information can be profiled that may be critical to performance optimization, for example, the idle time caused by communication or application imbalance:

![MPI Application Imbalance!](/doc/images/mpi-imbalance.png)

and the device-initiated communications that are executed on host:

![MPI Device-initiated Communications!](/doc/images/mpi-device-initiated.png)

The argument `mpi_counter` in the device-initiated communication event is a non-negative integer. It represents operation sequence number for identifying particular call triggered by a GPU kernel.

![mpi_counter Argument!](/doc/images/mpi-counter-parameter.png)

### Merge and View Traces from Multiple MPI Ranks

You can view the result files rank by rank. But often you may want to view the traces from multiple ranks at the same time.
To view traces from multiple MPI ranks, you can use **vtune-lite-mergetrace** tool to merge them first and then load the merged trace into
manually load the merged trace into https://ui.perfetto.dev/ or use **vtune-lite-view**.

```sh
vtune-lite-mergetrace -o <output-trace-file> <input-trace-file-1> <input-trace-file-2> <input-trace-file-3> ...
```
![Multiple MPI Ranks Host-Device Timelines!](/doc/images/multipl-ranks-timelines.png)

## Profile PyTorch

To profile PyTorch, you need to enclose the code to be profiled with

```sh
with torch.autograd.profiler.emit_itt():
    ......
```

For example:

```sh
with torch.autograd.profiler.emit_itt(record_shapes=False):
    for batch_idx, (data, target) in enumerate(train_loader):
        optimizer.zero_grad()
        data = data.to("xpu")
        target = target.to("xpu")
        with torch.xpu.amp.autocast(enabled=True, dtype=torch.bfloat16):
            output = model(data)
            loss = criterion(output, target)
        loss.backward()
        optimizer.step()
```

You also need to use one or more options from **--chrome-mpi-logging**,  **--chrome-ccl-logging** and **--chrome-dnn-logging** to enable PyTorch prifling, for example:

```sh
vtune-lite --chrome-ccl-logging python ./rn50.py
```
or
```sh
vtune-lite --chrome-dnn-logging python ./rn50.py
```
or
```sh
vtune-lite --chrome-mpi-logging --chrome-ccl-logging --chrome-dnn-logging python ./rn50.py
```

Other options can be used together with one or more of these options, for example:

```sh
vtune-lite --chrome-kernel-logging --chrome-mpi-logging --chrome-ccl-logging --chrome-dnn-logging python ./rn50.py
```

![PyTorch Profiling!](/doc/images/pytorch.png)

You can use **VTUNE_LITE_ENABLE_COLLECTION** environment variable to selectively enable/disable profiling.

```sh
with torch.autograd.profiler.emit_itt(record_shapes=False):
    os.environ["VTUNE_LITE_ENABLE_COLLECTION"] = "1"
    for batch_idx, (data, target) in enumerate(train_loader):
        optimizer.zero_grad()
        data = data.to("xpu")
        target = target.to("xpu")
        with torch.xpu.amp.autocast(enabled=True, dtype=torch.bfloat16):
            output = model(data)
            loss = criterion(output, target)
        loss.backward()
        optimizer.step()
        if (batch_idx == 2):
            os.environ["VTUNE_LITE_ENABLE_COLLECTION"] = "0"
```
Alternatively, you can use itt-python to do selective profiling as well. The itt-python can be installed from conda-forge

```sh
conda install -c conda-forge --override-channels itt-python
```

```sh
import itt
......

with torch.autograd.profiler.emit_itt(record_shapes=False):
    itt.resume()
    for batch_idx, (data, target) in enumerate(train_loader):
        optimizer.zero_grad()
        data = data.to("xpu")
        target = target.to("xpu")
        with torch.xpu.amp.autocast(enabled=True, dtype=torch.bfloat16):
            output = model(data)
            loss = criterion(output, target)
        loss.backward()
        optimizer.step()
        if (batch_idx == 2):
            itt.pause()
```

```sh
vtune-lite --chrome-kernel-logging --chrome-dnn-logging --conditional-collection python ./rn50.py
```

## Categorize GPU Kernels

In case of a large application, for example, LLaMA, there may be a lot of small kernels with long 
kernel names in the profiled data. To analyze the data at a high level, you may find the kernel categorizing script are helpful.

The summarizing and categorizing module (`vtune_lite_tools.summary.summary`, run with `python3 -m` and `/usr/share/vtune-lite/python` - or `scripts/` of a checkout - on `PYTHONPATH`) analyzes vtune-lite reports and aggregates kernels by categories. The summary is stored in `JSON` format (see example below) for further analysis or as input to other tools.

```json
{
  "allreduce_time": 660801949838.875,
  "allreduce_calls": 6937803.0,
  "matmul_time": 163155211000.0,
  "matmul_calls": 11520000.0,
  "attn_time": 53528349820.0,
  "attn_calls": 3276800.0,
  "norm_time": 26989135820.0,
  "norm_calls": 3379201.0,
  "mem_op_time": 4660369802.857142,
  "mem_op_calls": 873879.0,
}
```

Before runing the script, all summary outputs from all processes should be packed into a single `tarball`. 

```sh
vtune-lite -h -d -r mpirun -np 4 python ...
tar cfz vtune_lite_4_mpi_100iter.tgz output.*
```

The summary script takes the `tarball` and a schema file as inputs and aggregates kernels from all processes before categorizing them.

```sh
python3 -m vtune_lite_tools.summary.summary --input vtune_lite_4_mpi_100iter.tgz --schema schemas/LLaMA.json --output summary_4_mpi_100iter.json
```

The schema defines classes of kernels and how the kerenls should be categorized in INI format:

```ini
[matmul if equals to]
gemm_kernel

[matmul if starts with]
xpu::xetla::hgemm_caller
xpu::xetla::HgemmQKVKernel

[allreduce if ends with]
ALLREDUCE_SMALL
ALLREDUCE_MEDIUM
ALLREDUCE_LARGE
```

Each section starts with a category name (matmul, allreduce etc.) and a condition followed by a list of kernel names.
There are 3 kinds of conditions: equals to, starts with and ends with.

Before it can be used with the summary module, a schema needs to be converted to JSON format:

```sh
python3 -m vtune_lite_tools.summary.categorize --input LLaMA.ini --output LLaMA.json
```
 
## GPU Roofline

It is often desirable to estimate the peak performance of a GPU kernel on a specific device using the roofline model.  This can be done by running the **roofline.py** tool. 

```sh
$ python roofline.py -h
options:
  -h, --help            show this help message and exit
  --compute COMPUTE     compute metrics collected by vtune-lite
  --memory MEMORY       memory metrics collected by vtune-lite
  --app APP             application to profile
  --device DEVICE       device configuration file
  --output OUTPUT       output file in HTML format
  --vtune-lite VTUNE_LITE   path to vtune-lite executable if not in PATH

```
You can get the roofline in 2 ways:

1. run vtune-lite and roofline model at the same time 

```sh

python roofline.py --app <application> --device <device-config> --output <output-file>

```

If the path of **vtune-lite** is not set in your PATH environment, you need to explicitly specify it using **--vtune-lite** option:

```sh

python roofline.py --app <application> --device <device-config> --output <output-file> --vtune-lite <path-to-vtune-lite>

```

2. run vtune-lite to profile the application, then run roofline model

This is useful if you want to profile your workload once and later run the roofline model multiple times, or if you profile your workload on one machine, but need to run the roofline model on a different machine.

```sh

python roofline.py  --compute <compute-profile> --memory <memory-profile> --device <device-config> --output <output-file>

```
The `<compute-profile>` is created by running:

```sh

vtune-lite --g ComputeBasic -q --chrome-kernel-logging -o <compute-profile> <application>

```
The `<memory-profile>` is created by running: 

```sh

vtune-lite --g VectorEngine138 -q --chrome-kernel-logging -o <memory-profile> <application>

```
The `<device-config>` is required in both usage cases. This file is device specific and can be found in the **device_configs** folder.

The `<output-file>` is in HTML format, drawn with Bokeh. The file is self-contained (the charting code is embedded in it), so it can be loaded and viewed in a browser without network access:

![GPU Roofline and Kernel Summary!](/doc/images/roofline.png)

## Recommended Usage

How to make the best use of the tool and to get the most out of it really depends on what you want to do and what part of your code you want to focus on.

If you care about just the host activities, you don't need options for device profiling. If you just want to focus on one specific layer of the software stack, for example, the SYCL runtime, you can use the corresponding layer specific options to enable profiling only the layer of interest, for example, **--chrome-syclrt-logging**. Of course, if you need to see interactions between layers, you need to enable profiling multiple layers at the same time.

Similarly, if you care about just the device activities, you can use the options to turn on device profiling only. By default, device activities are profiled by thread (not GPU thread) and by Level Zero engines and/or OpenCL queues. This gives detailed information of how the device is utilized and if concurrencies between engines/queues match the expectations. In case you don't need the details and care only how the device is utilized in general, you may use **--chrome-no-thread-on-device** and/or **--chrome-no-engine-on-device** to turn one or both off.

Typically, you need options to enable profiling both host activities and device activities to understand how host and device are utilized and interacted. Ideally, you want both the concurrencies or overlappings between host activities and device activities and the concurrencies or overlappings between device engines maximized for best performance. Turning on profiling both host and device will give you the timelines of both and help you identify concurrency issues.

It is also recommended to start with device timing (**-d**) and/or host timing (**-h**) summaries. From the summaries, you can quickly spot the hot spots or the expensive kernels on device or calls on host. From the device summary, you will also learn if each kernel has occupancy and/or register spilling issues. Next, from the detailed timelines you will determine if these expensive device kernels or host calls are indeed performance bottlenecks to the overall performance.

Once a kernel is determined to be a performance bottleneck, it is time to figure out why its performance is not optimal. There can be multiple reasons why the kernel is not performant: cache misses, low occupancy, low ALU utilizations, execution unit stalls, etc. You can get answers from metric profiles using **-k"", **-q** or **--stall-sampling** option. In case of execution unit stall analysis, the **--stall-sampling** will give you instruction offsets, source lines and reasons of stalls.

In an interactive, for example Python, session, the **-t** option can be very useful with the kernel queuing, submission and execution data are output immediately after each kernel completes while your session is active.

### Device Profiling Overhead

Host-only options (for example **-h** or **--chrome-call-logging**) add little overhead. Device options (for example **-d** or **--chrome-kernel-logging**) instrument every kernel and command submission. To keep that cost low, vtune-lite queries the device timestamp from the driver at most once every 10 ms per thread and device. In between, it extrapolates the device time from the host clock. It starts extrapolating only after two driver queries agree, and at first resyncs every millisecond, lengthening the interval as it measures the device timer rate. To change the resync interval, use **--timestamp-resync-interval** with a value in microseconds, from **0** to **1000000**. A value of **0** queries the driver on every submission, as older versions did. If the device time cannot be extrapolated reliably on a device, vtune-lite prints a warning once and queries the driver on every submission for that device.

<!-- OSS-STRIP-BEGIN -->
## License

Intel® VTune™ Lite is distributed under the MIT License; see [LICENSE](LICENSE).
The third-party software built into Intel® VTune™ Lite and its license terms are listed
in [third-party-programs.txt](third-party-programs.txt). Both files are installed
to `share/doc/vtune-lite`.
<!-- OSS-STRIP-END -->
