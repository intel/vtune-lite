//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

#include <array>
#include <set>
#include <iostream>
#include <cstdio>
#include <cstdlib>

#if !defined(_WIN32) && (defined(__gnu_linux__) || defined(__unix__))

#if CXX_STD_FILESYSTEM_EXPERIMENTAL
#include <experimental/filesystem>
#define CXX_STD_FILESYSTEM_NAMESPACE std::experimental::filesystem
#else /* CXX_STD_FILESYSTEM_EXPERIMENTAL */
#include <filesystem>
#define CXX_STD_FILESYSTEM_NAMESPACE std::filesystem
#endif /* CXX_STD_FILESYSTEM_EXPERIMENTAL */

#include <sys/types.h>
#include <sys/wait.h>
#include <sys/time.h>
#include <sys/resource.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/random.h>
#include <unistd.h>
#include <signal.h>

#else /* !defined(_WIN32) && (defined(__gnu_linux__) || defined(__unix__)) */

#include <filesystem>
#define CXX_STD_FILESYSTEM_NAMESPACE std::filesystem

#endif /* !defined(_WIN32) && (defined(__gnu_linux__) || defined(__unix__)) */

#include <atomic>
#include <system_error>

#ifdef _WIN32
// Random folder name (BCryptGenRandom) and owner-only DACL (see CreatePrivateTempDir).
#include <windows.h>
#include <bcrypt.h>
#include <sddl.h>
#include "utils/win_child_follow.h"
#include <vector>
#endif /* _WIN32 */

#include <csignal>
#include <stdlib.h>
#include "ze_metrics.h"
#include "kernel_asm_writer.h"
#include "utils/utils.h"
#include "cli_options.h"
#include "metric_config_validator.h"
#include "version.h"
#include "vtune_lite_commit_hash.h"
#include "unicontrol.h"
#include "logger_factory.h"
#include "unitimer.h"
#include "utils_host.h"

#if !defined(VTUNE_LITE_INSTALL_LIBDIR)
#define VTUNE_LITE_INSTALL_LIBDIR "lib"
#endif /* VTUNE_LITE_INSTALL_LIBDIR */

// Atomic so DisableProfiling() can run from both the normal exit path and
// CleanUp() (a signal may arrive while the normal path is deleting it) and the
// profiler is deleted exactly once.
static std::atomic<ZeMetricProfiler*> metric_profiler{nullptr};
static bool idle_sampling = false;

// ============================================================================
// CLI option table: the single source of truth for argument parsing, the
// --help text (Usage), and --print-options-schema. Add or rename a flag by editing
// one row of kCliOptions[] below; ParseArgs, Usage and the JSON schema all derive
// from it. The generic engine lives in cli_options.h for reuse by other tools;
// ArgParseState (this file's Ctx) and FinalizeParse are vtune-lite-specific.
// ============================================================================

// Shared state written by handlers, consumed after the parse loop by FinalizeParse.
struct ArgParseState {
  char* progname_ = nullptr;
  int   app_index_ = 1;
  bool  show_metric_list_ = false;
  const char* gen_metric_config_ = nullptr;
  bool  stall_sampling_ = false;
  bool  metric_sampling_ = false;
  bool  devices_to_sample_present_ = false;
  std::set<int> ranks_to_sample_;
  std::set<int> devices_to_sample_;
};

// ParseArgs result for an error that was already reported in detail: exit with
// status 1 without the generic "Invalid command line" message and usage text.
static constexpr int kParseErrorReported = -2;

using CliOption = cli::CliOption<ArgParseState>;
using Status    = cli::Status;

// Row factories for the kCliOptions[] table below: Opt::Bool, Opt::Value, Opt::BoolH, ...
using Opt = cli::Factory<ArgParseState>;

void Usage(char* progname);
void PrintOptionsSchema(std::ostream& os);
static int FinalizeParse(ArgParseState& st);

bool IsAlphanumericString(const std::string& str) {
  return std::all_of(str.begin(), str.end(), [](unsigned char c) {return std::isalnum(c);});
}

bool IsNumericString(const std::string& str) {
  return std::all_of(str.begin(), str.end(), [](unsigned char c) {return std::isdigit(c);});
}

// A signal number: non-empty, digits only, not zero (signal 0 only probes a process).
static bool IsSignalNumber(const std::string& str) {
  return !str.empty() && IsNumericString(str) && str.find_first_not_of('0') != std::string::npos;
}

#if BUILD_WITH_L0
// 0 to 1000000 microseconds; the collector parses it the same way.
static bool IsTimestampResyncInterval(const std::string& str) {
  uint64_t ns = 0;
  return !str.empty() && ParseTimestampResyncInterval(str, ns);
}
#endif /* BUILD_WITH_L0 */

static bool IsZeroOrOne(const std::string& str) {
  return str == "0" || str == "1";
}

#if BUILD_WITH_PERFETTO
static bool IsTraceFormat(const std::string& str) {
  return str == "json" || str == "protobuf";
}
#endif /* BUILD_WITH_PERFETTO */

void SetTracingEnvironment() {
  utils::SetEnv("ZE_ENABLE_TRACING_LAYER", "1");
}

// 64 random bits from the OS as 16 hex characters: the per-run id in the names
// of the launcher-to-collector control segments (see unicontrol.h).
static bool GenerateControlId(std::string& id) {
  unsigned char rnd[8];
#ifdef _WIN32
  if (BCryptGenRandom(nullptr, rnd, sizeof(rnd), BCRYPT_USE_SYSTEM_PREFERRED_RNG) != 0) {
    return false;
  }
#else /* _WIN32 */
  size_t got = 0;
  while (got < sizeof(rnd)) {
    const ssize_t n = getrandom(rnd + got, sizeof(rnd) - got, 0);
    if (n < 0) {
      if (errno == EINTR) {
        continue;
      }
      return false;
    }
    got += static_cast<size_t>(n);
  }
#endif /* _WIN32 */
  char text[2 * sizeof(rnd) + 1];
  for (size_t i = 0; i < sizeof(rnd); ++i) {
    snprintf(text + 2 * i, 3, "%02x", rnd[i]);
  }
  id = text;
  return true;
}

void SetProfilingEnvironment() {
  utils::SetEnv("ZET_ENABLE_METRICS", "1");
}

void SetSysmanEnvironment() {
  utils::SetEnv("ZES_ENABLE_SYSMAN", "1");
}

// ============================================================================
// Handlers for flags that are not a plain 1:1 "set one env var" mapping.
// ============================================================================

static Status OnOutput(ArgParseState&, const CliOption&, const char* value) {
  utils::SetEnv("VTUNE_LITE_LogToFile", "1");
  utils::SetEnv("VTUNE_LITE_LogFilename", value);
  return Status::Ok;
}

static Status OnOutputDirPath(ArgParseState&, const CliOption&, const char* value) {
  utils::SetEnv("VTUNE_LITE_TraceOutputDirPath", "1");
  utils::SetEnv("VTUNE_LITE_TraceOutputDir", value);
  return Status::Ok;
}

static Status OnResultDir(ArgParseState&, const CliOption&, const char* value) {
  utils::SetEnv("VTUNE_LITE_UseResultDirectory", "1");
  utils::SetEnv("VTUNE_LITE_ResultDirectory", value);
  return Status::Ok;
}

#if BUILD_WITH_ITT
static Status OnCclSummaryReport(ArgParseState&, const CliOption&, const char*) {
  utils::SetEnv("VTUNE_LITE_CclSummaryReport", "1");
  utils::SetEnv("VTUNE_LITE_ChromeIttLogging", "1");
  utils::SetEnv("CCL_ITT_LEVEL", "1");
  return Status::Ok;
}

static Status OnChromeCclLogging(ArgParseState&, const CliOption&, const char*) {
  utils::SetEnv("VTUNE_LITE_ChromeCclLogging", "1");
  utils::SetEnv("VTUNE_LITE_ChromeIttLogging", "1");
  utils::SetEnv("CCL_ITT_LEVEL", "1");
  return Status::Ok;
}

static Status OnChromeDnnLogging(ArgParseState&, const CliOption&, const char*) {
  utils::SetEnv("VTUNE_LITE_ChromeIttLogging", "1");
  // what should be set here?
  return Status::Ok;
}
#endif /* BUILD_WITH_ITT */

#if BUILD_WITH_MPI
static Status OnChromeMpiLogging(ArgParseState&, const CliOption&, const char*) {
  utils::SetEnv("VTUNE_LITE_ChromeMpiLogging", "1");
  utils::SetEnv("VTUNE_LITE_ChromeIttLogging", "1");
  return Status::Ok;
}
#endif /* BUILD_WITH_MPI */

#if BUILD_WITH_XPTI
// (C) SYCL runtime and Unified Runtime tracing are decoupled:
//   --chrome-syclrt-logging  traces the SYCL runtime
//   --chrome-ur-logging      traces the Unified Runtime (layer beneath SYCL rt)
//   --chrome-sycl-logging    kept for backward compatibility; both of the above
static Status OnXptiLogging(ArgParseState&, const CliOption& o, const char*) {
  const bool sycl = (strcmp(o.name_, "--chrome-sycl-logging") == 0);
  if (sycl || strcmp(o.name_, "--chrome-syclrt-logging") == 0) {
    utils::SetEnv("VTUNE_LITE_ChromeSyclRuntimeLogging", "1");
  }
  if (sycl || strcmp(o.name_, "--chrome-ur-logging") == 0) {
    utils::SetEnv("VTUNE_LITE_ChromeUrLogging", "1");
    utils::SetEnv("UR_ENABLE_LAYERS", "UR_LAYER_TRACING");
  }
  utils::SetEnv("XPTI_TRACE_ENABLE", "1");
#ifdef _WIN32
  utils::SetEnv("XPTI_SUBSCRIBERS", "vtune_lite_tool.dll");
  if (utils::GetEnv("XPTI_FRAMEWORK_DISPATCHER").empty()) {
    utils::SetEnv("XPTI_FRAMEWORK_DISPATCHER", "xptifw.dll");
  }
#else /* _WIN32 */
  utils::SetEnv("XPTI_SUBSCRIBERS", "libvtune_lite_tool.so");
  // XPTI_FRAMEWORK_DISPATCHER is chosen in SetXptiDispatcher() once the
  // child's LD_LIBRARY_PATH is final.
#endif /* _WIN32 */
  return Status::Ok;
}
#endif /* BUILD_WITH_XPTI */

#if BUILD_WITH_L0
// These flags only record intent; the actual logic runs in FinalizeParse
// once every flag has been seen (mutual exclusion, defaulting, MPI-rank gating).
static Status OnStallSampling(ArgParseState& st, const CliOption&, const char*) {
  st.stall_sampling_ = true;
  return Status::Ok;
}

static Status OnMetricSampling(ArgParseState& st, const CliOption&, const char*) {
  utils::SetEnv("VTUNE_LITE_KernelMetrics", "1");
  st.metric_sampling_ = true;
  return Status::Ok;
}

static Status OnMetricList(ArgParseState& st, const CliOption&, const char*) {
  st.show_metric_list_ = true;  // PrintMetricList runs in FinalizeParse
  return Status::Ok;
}

static Status OnGenMetricConfig(ArgParseState& st, const CliOption&, const char* value) {
  st.gen_metric_config_ = value;  // GenMetricConfig runs in FinalizeParse
  return Status::Ok;
}

static Status OnIdleSampling(ArgParseState&, const CliOption&, const char*) {
  idle_sampling = true;  // file-scope global, consumed by main()
  return Status::Ok;
}

// Repeated --ranks-to-sample flags accumulate into VTUNE_LITE_RanksToSample.
static Status OnRanksToSample(ArgParseState& st, const CliOption&, const char* value) {
  std::string ranks = utils::GetEnv("VTUNE_LITE_RanksToSample");
  if (ranks.empty()) {
    utils::SetEnv("VTUNE_LITE_RanksToSample", value);
  } else {
    ranks += ",";
    ranks += value;
    utils::SetEnv("VTUNE_LITE_RanksToSample", ranks.c_str());
  }
  st.ranks_to_sample_.clear();
  if (GetZeRanksToSample(st.ranks_to_sample_) != 0) {
    std::cerr << "[ERROR] Invalid MPI ranks to sample" << std::endl;
    return Status::Error;
  }
  return Status::Ok;
}

// Repeated --devices-to-sample flags accumulate into VTUNE_LITE_DevicesToSampleArg.
static Status OnDevicesToSample(ArgParseState& st, const CliOption&, const char* value) {
  st.devices_to_sample_present_ = true;
  std::string devices = utils::GetEnv("VTUNE_LITE_DevicesToSampleArg");
  if (devices.empty()) {
    utils::SetEnv("VTUNE_LITE_DevicesToSampleArg", value);
  } else {
    devices += ",";
    devices += value;
    utils::SetEnv("VTUNE_LITE_DevicesToSampleArg", devices.c_str());
  }
  st.devices_to_sample_.clear();
  if (GetZeDevicesToSample(st.devices_to_sample_) != 0) {
    std::cout << "[ERROR] Invalid devices to sample" << std::endl;
    return Status::Error;
  }
  return Status::Ok;
}

// Print-and-exit.
static Status OnDeviceList(ArgParseState&, const CliOption&, const char*) {
  SetSysmanEnvironment();  // enable ZES_ENABLE_SYSMAN
  PrintDeviceList();
  return Status::ExitOk;
}
#endif /* BUILD_WITH_L0 */

static Status OnHelp(ArgParseState& st, const CliOption&, const char*) {
  Usage(st.progname_);
  return Status::ExitOk;
}

static Status OnVersion(ArgParseState&, const CliOption&, const char*) {
  std::cout << VTUNE_LITE_VERSION << " (" << COMMIT_HASH << ")" << std::endl;
  return Status::ExitOk;
}

static Status OnPrintOptionsSchema(ArgParseState&, const CliOption&, const char*) {
  PrintOptionsSchema(std::cout);  // runs before any Level Zero init => HW-independent
  return Status::ExitOk;
}

// ============================================================================
// The option table.
// ============================================================================
inline constexpr CliOption kCliOptions[] = {
#if BUILD_WITH_L0 || BUILD_WITH_OPENCL
  Opt::Bool("--call-logging", "-c", "core", "Trace host API calls", "VTUNE_LITE_CallLogging"),
  Opt::Bool("--host-timing", "-h", "core", "Report host API execution time", "VTUNE_LITE_HostTiming"),
  Opt::Bool("--device-timing", "-d", "core", "Report kernels execution time", "VTUNE_LITE_DeviceTiming"),
#endif /* BUILD_WITH_L0 || BUILD_WITH_OPENCL */
#if BUILD_WITH_ITT
  Opt::BoolH("--ccl-summary-report", "-r", "core", "Report CCL execution time summary", OnCclSummaryReport),
#endif /* BUILD_WITH_ITT */
#if BUILD_WITH_L0 || BUILD_WITH_OPENCL
  Opt::Bool("--kernel-submission", "-s", "core",
       "Report append (queued), submit and execute intervals for kernels", "VTUNE_LITE_KernelSubmission"),
  Opt::Bool("--device-timeline", "-t", "core", "Report device timeline", "VTUNE_LITE_DeviceTimeline"),
#endif /* BUILD_WITH_L0 || BUILD_WITH_OPENCL */
#if BUILD_WITH_L0
  Opt::Value("--timestamp-resync-interval", nullptr, "int", "core", "interval",
        "Query the device timestamp from the driver at most once per <interval> us per thread and device, "
        "and extrapolate it in between (Level Zero only; default is 10000 us, 0 queries on every submission)",
        "VTUNE_LITE_TimestampResyncInterval", IsTimestampResyncInterval, "10000"),
#endif /* BUILD_WITH_L0 */
#if BUILD_WITH_OPENCL
  Opt::Bool("--opencl", nullptr, "core", "Trace OpenCL", "VTUNE_LITE_OpenCLTracing"),
#endif /* BUILD_WITH_OPENCL */
#if BUILD_WITH_OMP
  Opt::Bool("--chrome-omp-logging", nullptr, "chrome", "Trace OpenMP", "VTUNE_LITE_ChromeOmpLogging"),
#endif /* BUILD_WITH_OMP */
#if BUILD_WITH_MPI
  Opt::BoolH("--chrome-mpi-logging", nullptr, "chrome", "Trace MPI", OnChromeMpiLogging),
#endif /* BUILD_WITH_MPI */
#if BUILD_WITH_XPTI
  Opt::BoolH("--chrome-syclrt-logging", nullptr, "chrome", "Trace SYCL runtime", OnXptiLogging),
  Opt::BoolH("--chrome-ur-logging", nullptr, "chrome",
        "Trace Unified Runtime (implementation layer beneath the SYCL runtime)", OnXptiLogging),
  Opt::BoolH("--chrome-sycl-logging", nullptr, "chrome",
        "Trace SYCL runtime and Unified Runtime (same as --chrome-syclrt-logging --chrome-ur-logging)",
        OnXptiLogging),
#endif /* BUILD_WITH_XPTI */
#if BUILD_WITH_ITT
  Opt::BoolH("--chrome-ccl-logging", nullptr, "chrome", "Trace oneCCL", OnChromeCclLogging),
  Opt::BoolH("--chrome-dnn-logging", nullptr, "chrome", "Trace oneDNN", OnChromeDnnLogging),
#endif /* BUILD_WITH_ITT */
#if BUILD_WITH_L0 || BUILD_WITH_OPENCL
  Opt::Bool("--chrome-call-logging", nullptr, "chrome",
       "Trace Level Zero and/or OpenCL host calls", "VTUNE_LITE_ChromeCallLogging"),
  Opt::Bool("--chrome-kernel-logging", nullptr, "chrome",
       "Trace device and host kernel activities", "VTUNE_LITE_ChromeKernelLogging"),
  Opt::Bool("--chrome-device-logging", nullptr, "chrome", "Trace device activities", "VTUNE_LITE_ChromeDeviceLogging"),
#endif /* BUILD_WITH_L0 || BUILD_WITH_OPENCL */
#if BUILD_WITH_ITT
  Opt::Bool("--chrome-itt-logging", nullptr, "chrome",
       "Trace activities in applications instrumented using Intel(R) Instrumentation and Tracing Technology APIs",
       "VTUNE_LITE_ChromeIttLogging"),
#endif /* BUILD_WITH_ITT */
#if BUILD_WITH_L0 || BUILD_WITH_OPENCL
  Opt::Bool("--chrome-no-thread-on-device", nullptr, "chrome",
       "Trace device activities without per-thread info", "VTUNE_LITE_ChromeNoThreadOnDevice"),
#endif /* BUILD_WITH_L0 || BUILD_WITH_OPENCL */
#if BUILD_WITH_L0
  Opt::Bool("--chrome-no-engine-on-device", nullptr, "chrome",
       "Trace device activities without per-Level-Zero-engine-or-OpenCL-queue info",
       "VTUNE_LITE_ChromeNoEngineOnDevice"),
#endif /* BUILD_WITH_L0 */
  Opt::Value("--chrome-event-buffer-size", nullptr, "int", "chrome", "number-of-events",
        "Size of event buffer on host per host thread (default is -1 or unlimited)",
        "VTUNE_LITE_ChromeEventBufferSize", nullptr, "-1"),
#ifndef _WIN32
  Opt::Value("--chrome-kmd-logging", nullptr, "path", "chrome", "script",
        "Trace OS/KMD activities. The argument <script> file defines the OS kernel or device driver activities to trace",
        "VTUNE_LITE_ChromeKmdLogging").PathFile(),
#endif /* _WIN32 */

#if BUILD_WITH_L0
  Opt::Bool("--metric-query", "-q", "metrics",
       "Query hardware metrics for each kernel instance (Level Zero)", "VTUNE_LITE_MetricQuery")
      .Conflicts("--metric-sampling,--stall-sampling"),
  Opt::BoolH("--metric-sampling", "-k", "metrics",
        "Sample hardware performance metrics for each kernel instance in time-based mode", OnMetricSampling)
      .Conflicts("--metric-query,--stall-sampling"),
  Opt::BoolH("--stall-sampling", nullptr, "metrics",
        "Sample hardware execution unit stalls. Valid for Intel(R) Data Center GPU Max Series and later GPUs",
        OnStallSampling)
      .Conflicts("--metric-query,--metric-sampling"),
  Opt::Bool("--skip-def-analysis", nullptr, "metrics",
       "Skip the dependency analysis behind the stall report's Dependency column and the .asm files' defs, which can take long for large kernels. Needs EU stall sampling (--stall-sampling, or -k -g EuStallSampling) or --capture-assembly",
       "VTUNE_LITE_SkipDefAnalysis")
      .Requires("--stall-sampling,--metric-sampling,--capture-assembly"),
  Opt::Bool("--capture-assembly", nullptr, "metrics",
       "Write the assembly of every kernel created to the asm directory. Valid with -q/-k; implied by --stall-sampling",
       "VTUNE_LITE_CaptureAssembly")
      .Requires("--metric-query,--metric-sampling,--stall-sampling"),
  Opt::Value("--group", "-g", "enum", "metrics", "metric-group",
        "Hardware metric group (ComputeBasic by default)", "VTUNE_LITE_MetricGroup", nullptr, "ComputeBasic")
      .ChoicesFrom("metric-groups").Requires("--metric-query,--metric-sampling,--stall-sampling"),
  Opt::Value("--metric-config", nullptr, "path", "metrics", "filename",
        "Configuration file with metrics to collect", "VTUNE_LITE_MetricConfig")
      .PathFile().Requires("--metric-query,--metric-sampling"),
  Opt::Value("--sampling-interval", "-i", "float", "metrics", "interval",
        "Hardware performance metric sampling interval in us, fractional values allowed (default is " DEFAULT_SAMPLING_INTERVAL_US_STR " us) in time-based mode",
        "VTUNE_LITE_SamplingInterval", nullptr, DEFAULT_SAMPLING_INTERVAL_US_STR)
      .Requires("--metric-query,--metric-sampling,--stall-sampling"),
  Opt::ValueH("--ranks-to-sample", nullptr, "string", "metrics", "ranks",
         "MPI ranks to sample. The argument <ranks> is a list of comma separated MPI ranks", OnRanksToSample),
  Opt::ValueH("--devices-to-sample", nullptr, "string", "metrics", "devices",
         "Devices ID to sample. The argument <devices> is a list of comma separated devices as reported by --device-list",
         OnDevicesToSample),
  Opt::BoolH("--idle-sampling", nullptr, "metrics", "Continue metric sampling while the device is idle", OnIdleSampling),
  Opt::Action("--device-list", "metrics", "Print available devices", OnDeviceList),
  Opt::Action("--metric-list", "metrics", "Print available metric groups and metrics", OnMetricList),
  Opt::ValueH("--gen-metric-config", nullptr, "path", "metrics", "filename",
         "Generate a metric configuration file template with all supported predefined and programmable metrics",
         OnGenMetricConfig).PathFile(),
  Opt::Value("--include-kernels", nullptr, "string", "filter", "kernel-names",
        "Trace kernels, the names of which contain substrings in the comma-separated <kernel-names> (Level Zero only)",
        "VTUNE_LITE_IncludeKernels"),
  Opt::Value("--exclude-kernels", nullptr, "string", "filter", "kernel-names",
        "Trace kernels, the names of which do not contain any substrings in the comma-separated <kernel-names> (Level Zero only)",
        "VTUNE_LITE_ExcludeKernels"),
  Opt::Value("--include-kernels-file", nullptr, "path", "filter", "file",
        "Same as --include-kernels, except that the kernel name substrings are in <file>",
        "VTUNE_LITE_IncludeKernelsFile").PathFile(),
  Opt::Value("--exclude-kernels-file", nullptr, "path", "filter", "file",
        "Same as --exclude-kernels, except that the kernel name substrings are in <file>",
        "VTUNE_LITE_ExcludeKernelsFile").PathFile(),
#endif /* BUILD_WITH_L0 */

  Opt::ValueH("--result-dir", nullptr, "path", "output", "path",
         "Output result to a hierarchical directory", OnResultDir)
      .PathDir().Conflicts("--output,--output-dir-path"),
  Opt::ValueH("--output", "-o", "path", "output", "filename",
         "Output profiling result to file", OnOutput)
      .PathFile().Conflicts("--result-dir,--output-dir-path"),
  Opt::ValueH("--output-dir-path", nullptr, "path", "output", "path",
         "Output result to a flat directory", OnOutputDirPath)
      .PathDir().Conflicts("--result-dir,--output"),
#if BUILD_WITH_PERFETTO
  Opt::Value("--output-format", nullptr, "enum", "output", "format",
        "Timeline trace format: \"protobuf\" (Perfetto, default) or \"json\" (Chrome trace)",
        "VTUNE_LITE_OutputFormat", IsTraceFormat, "protobuf", "json,protobuf"),
#endif /* BUILD_WITH_PERFETTO */

  Opt::Bool("--start-paused", nullptr, "session",
       "Start the tool with tracing and profiling paused", "VTUNE_LITE_StartPaused"),
  Opt::Value("--follow-child-process", nullptr, "enum", "session", "0/1",
        "0: Do not follow or profile child processes; 1: Follow and profile child processes (default)",
        "VTUNE_LITE_FollowChildProcess", IsZeroOrOne, "1", "0,1"),
  Opt::Value("--session", nullptr, "string", "session", "session",
        "Name this session for dynamic control. The argument <session> is an alphanumeric string",
        "VTUNE_LITE_Session", IsAlphanumericString),
  Opt::Value("--teardown-on-signal", nullptr, "int", "session", "signum",
        "Try to gracefully shut down in case the application crashes or is terminated or <signum> is raised",
        "VTUNE_LITE_TeardownOnSignal", IsSignalNumber),
  // pause/resume/stop stay in --help and dispatch, but are SchemaOmit()ted:
  // the launcher UI drives session control with dedicated buttons, not the form.
  Opt::Value("--pause", nullptr, "string", "session", "session",
        "Pause session <session>. The argument <session> must be the same session named with --session option",
        "VTUNE_LITE_PauseSession", IsAlphanumericString).SchemaOmit(),
  Opt::Value("--resume", nullptr, "string", "session", "session",
        "Resume session <session>. The argument <session> must be the same session named with --session option",
        "VTUNE_LITE_ResumeSession", IsAlphanumericString).SchemaOmit(),
  Opt::Value("--stop", nullptr, "string", "session", "session",
        "Stop session <session>. The argument <session> must be the same session named with --session option",
        "VTUNE_LITE_StopSession", IsAlphanumericString).SchemaOmit(),

  Opt::Bool("--verbose", "-v", "misc", "Enable verbose mode to show kernel shapes", "VTUNE_LITE_Verbose"),
  Opt::Bool("--demangle", nullptr, "misc",
       "Demangle kernel names. For OpenCL backend only. Kernel names are always demangled for Level Zero backend",
       "VTUNE_LITE_Demangle"),
  Opt::Bool("--no-kernel-signature", nullptr, "misc",
       "Show kernel names without their signatures, e.g. allreduce_small_impl() instead of "
       "allreduce_small_impl(void const**, ...)::{lambda...}. Kernel shapes are kept. "
       "Full signatures are shown by default",
       "VTUNE_LITE_NoKernelSignature"),
#if BUILD_WITH_L0 || BUILD_WITH_OPENCL
  Opt::Bool("--separate-tiles", nullptr, "misc",
       "Trace each tile separately in case of implicit scaling", "VTUNE_LITE_KernelOnSeparateTiles"),
#endif /* BUILD_WITH_L0 || BUILD_WITH_OPENCL */
  Opt::Bool("--tid", nullptr, "misc", "Output TID in host API trace", "VTUNE_LITE_Tid"),
  Opt::Bool("--pid", nullptr, "misc", "Output PID in host API and device activity trace", "VTUNE_LITE_Pid"),

  Opt::Action("--version", "misc", "Print version", OnVersion),
  Opt::Action("--help", "misc",
         "Show this help message and exit. Please refer to the README.md file for further details", OnHelp),

  // ---- hidden: internal/deprecated flags (excluded from --help, still in JSON) ----
  Opt::Bool("--conditional-collection", nullptr, "session",
       "Enable conditional collection. This option is deprecated. Use --start-paused instead",
       "VTUNE_LITE_StartPaused", /*hidden=*/true),
  Opt::Value("--reset-event-on-device", nullptr, "enum", "session", "0/1",
        "Internal: reset events on device", "VTUNE_LITE_ResetEventOnDevice", IsZeroOrOne,
        /*def=*/nullptr, /*choices=*/"0,1", /*hidden=*/true),
  Opt::Value("--counter-based-events", nullptr, "enum", "session", "0/1",
        "Internal: time commands on in-order immediate command lists with counter-based events (default 1)",
        "VTUNE_LITE_CounterBasedEvents", IsZeroOrOne,
        /*def=*/nullptr, /*choices=*/"0,1", /*hidden=*/true),
  Opt::Bool("--system-time", nullptr, "misc", "Internal: use system time", "VTUNE_LITE_SystemTime", /*hidden=*/true),
  Opt::Action("--print-options-schema", "misc", "Print the option schema as JSON and exit", OnPrintOptionsSchema, /*hidden=*/true),
};

// Group id -> human label, for the launcher form's section headers.
using CliGroup = cli::CliGroup;
inline constexpr CliGroup kCliGroups[] = {
  {"core",    "Core Collection"},
  {"chrome",  "Chrome Timeline"},
  {"metrics", "Hardware Metrics"},
  {"filter",  "Kernel Filtering"},
  {"output",  "Output"},
  {"session", "Session & Control"},
  {"misc",    "Formatting & Misc"},
};

// Emit the build's flag schema for the launcher UI. Covers the mechanical
// attributes, the group labels, and the schema-only relations set via
// CliOption's chained modifiers (pathKind, conflictsWith, requires,
// choicesFrom). Flags marked SchemaOmit() (pause/resume/stop) are excluded --
// the extension drives those with dedicated UI, not the generic form.
void PrintOptionsSchema(std::ostream& os) {
  std::string header("  \"schemaVersion\": 1,\n");
  header += "  \"vtuneLiteVersion\": \"";
  header += VTUNE_LITE_VERSION;
  header += " (";
  header += COMMIT_HASH;
  header += ")\",\n";
  header += "  \"build\": { \"L0\": " + std::to_string(BUILD_WITH_L0);
  header += ", \"OPENCL\": " + std::to_string(BUILD_WITH_OPENCL);
  header += ", \"ITT\": " + std::to_string(BUILD_WITH_ITT);
  header += ", \"XPTI\": " + std::to_string(BUILD_WITH_XPTI);
  header += ", \"MPI\": " + std::to_string(BUILD_WITH_MPI);
  header += ", \"OMP\": " + std::to_string(BUILD_WITH_OMP);
  header += ", \"PERFETTO\": " + std::to_string(BUILD_WITH_PERFETTO);
  header += " },\n";
  cli::PrintOptionsSchema<ArgParseState>(os, kCliGroups, std::size(kCliGroups),
                                     kCliOptions, std::size(kCliOptions), header);
}

static void PrintBuildBanner() {
  std::cout << "(Built with ";
  std::cout << "BUILD_WITH_L0=" << BUILD_WITH_L0 << ", ";
  std::cout << "BUILD_WITH_OPENCL=" << BUILD_WITH_OPENCL << ", ";
  std::cout << "BUILD_WITH_ITT=" << BUILD_WITH_ITT << ", ";
  std::cout << "BUILD_WITH_XPTI=" << BUILD_WITH_XPTI << ", ";
  std::cout << "BUILD_WITH_MPI=" << BUILD_WITH_MPI << ", ";
  std::cout << "BUILD_WITH_OMP=" << BUILD_WITH_OMP << ", ";
  std::cout << "BUILD_WITH_PERFETTO=" << BUILD_WITH_PERFETTO;
  std::cout << ")" << std::endl;
}

void Usage(char* progname) {
  PrintBuildBanner();
  cli::Usage<ArgParseState>(std::cout, progname, kCliOptions, std::size(kCliOptions));
}

int ParseArgs(int argc, char* argv[]) {
  ArgParseState st;
  st.progname_ = argv[0];

  int app_index = cli::ParseArgs<ArgParseState>(argc, argv, kCliOptions, std::size(kCliOptions), st);
  if (app_index <= 0) {
    return app_index;
  }
  st.app_index_ = app_index;

  return FinalizeParse(st);
}

// True when stall sampling is on: by --stall-sampling, or by -k with the EuStallSampling group.
static bool IsStallSampling() {
  return utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1" &&
         utils::GetEnv("VTUNE_LITE_MetricGroup") == "EuStallSampling";
}

// True when a metric run should behave as if -d were given, either to turn on
// the kernel tracing that metric attribution needs, or to get the device-timing
// report a stall capture into a result directory wants.
static bool NeedsImplicitDeviceTiming() {
  if (!utils::GetEnv("VTUNE_LITE_DeviceTiming").empty()) {
    return false;  // the user asked for it already
  }
  if (utils::GetEnv("VTUNE_LITE_ChromeKernelLogging").empty() &&
      utils::GetEnv("VTUNE_LITE_ChromeDeviceLogging").empty()) {
    return true;  // nothing else derives kernel_tracing, so no .kprops map
  }
  // Kernel tracing is covered, but chrome logging writes no timing report.
  return utils::GetEnv("VTUNE_LITE_UseResultDirectory") == "1" &&
         utils::GetEnv("VTUNE_LITE_MetricGroup") == "EuStallSampling";
}

static int FinalizeParse(ArgParseState& st) {
#ifndef _WIN32
  if (!utils::GetEnv("VTUNE_LITE_ChromeKmdLogging").empty()) {
    if (geteuid() != 0) {
      std::cout << "[ERROR] OS kernel tracing requires root privilege" << std::endl;
      return -1;
    }
  }
#endif /* _WIN32 */
  if (!utils::GetEnv("VTUNE_LITE_PauseSession").empty()) {
    UniController::TemporalPause(utils::GetEnv("VTUNE_LITE_PauseSession").c_str());
    return 0;
  }

  if (!utils::GetEnv("VTUNE_LITE_ResumeSession").empty()) {
    UniController::TemporalResume(utils::GetEnv("VTUNE_LITE_ResumeSession").c_str());
    return 0;
  }

  if (!utils::GetEnv("VTUNE_LITE_StopSession").empty()) {
    UniController::TemporalStop(utils::GetEnv("VTUNE_LITE_StopSession").c_str());
    return 0;
  }

#if BUILD_WITH_PERFETTO
  // JSON timestamps are epoch microseconds in a double, too large to keep
  // nanosecond resolution: back-to-back events can end up overlapping in the
  // viewer. Protobuf keeps integer nanoseconds.
  if (utils::GetEnv("VTUNE_LITE_OutputFormat") == "json") {
    std::cerr << "[WARNING] JSON trace timestamps have limited precision, so adjacent events may "
                 "appear to overlap in the timeline. Consider using --output-format protobuf (the default)."
              << std::endl;
  }
#endif /* BUILD_WITH_PERFETTO */

  if (utils::GetEnv("VTUNE_LITE_FollowChildProcess").empty()) {
    utils::SetEnv("VTUNE_LITE_FollowChildProcess", "1");  // default is to follow child processes
  }

#ifdef _WIN32
  // A followed child can start in another directory: export the paths of the
  // output and filter files absolute so every process names the same files.
  // GetFullPathNameA is MBCS aware (a DBCS trail byte 0x5C is not a separator)
  // and resolves drive-relative and root-relative forms.
  // Always set explicitly: a value inherited from an outer launcher must not leak in.
  utils::SetEnv("VTUNE_LITE_LogFilenameBare", "0");
  if (utils::GetEnv("VTUNE_LITE_FollowChildProcess") != "0") {
    for (const char* name : {"VTUNE_LITE_LogFilename", "VTUNE_LITE_TraceOutputDir", "VTUNE_LITE_ResultDirectory",
                             "VTUNE_LITE_IncludeKernelsFile", "VTUNE_LITE_ExcludeKernelsFile",
                             "VTUNE_LITE_MetricConfig"}) {
      const std::string value = utils::GetEnv(name);
      if (value.empty()) {
        continue;
      }
      // The reports use -o relative to the working directory, but the asm output
      // treats a bare -o name as "in the --output-dir-path directory". Export -o
      // absolute and remember that it was bare (LegacyLoggerFactory::GetReportDirPath()).
      if (std::string(name) == "VTUNE_LITE_LogFilename" &&
          !CXX_STD_FILESYSTEM_NAMESPACE::path(value).has_parent_path()) {
        utils::SetEnv("VTUNE_LITE_LogFilenameBare", "1");
      }
      char full[MAX_PATH];
      const DWORD n = GetFullPathNameA(value.c_str(), MAX_PATH, full, nullptr);
      if (n > 0 && n < MAX_PATH) {
        utils::SetEnv(name, full);
      }
    }
  }
#endif /* _WIN32 */

  if (st.stall_sampling_) {
    if (st.metric_sampling_ && (utils::GetEnv("VTUNE_LITE_MetricGroup") != "EuStallSampling")) {
      std::cerr << "[ERROR] Stall sampling cannot be enabled together with other metric group sampling" << std::endl;
      return -1;
    }
    if (utils::GetEnv("VTUNE_LITE_MetricGroup").empty()) {
      utils::SetEnv("VTUNE_LITE_MetricGroup", "EuStallSampling");
    }
    utils::SetEnv("VTUNE_LITE_KernelMetrics", "1");
  }

  // --capture-assembly needs -q/-k (or --stall-sampling, which already writes the sampled kernels'
  // assembly). Checked before MPI rank gating, so all ranks agree; it is resolved further below.
  if (utils::GetEnv("VTUNE_LITE_CaptureAssembly") == "1" && !st.stall_sampling_ &&
      utils::GetEnv("VTUNE_LITE_MetricQuery") != "1" && !st.metric_sampling_) {
    std::cerr << "[ERROR] Option --capture-assembly requires --metric-query (-q) or --metric-sampling (-k)" << std::endl;
    return kParseErrorReported;
  }

  // The dependency analysis runs only where kernels are disassembled: EU stall sampling
  // (--stall-sampling, or -k -g EuStallSampling, whichever sets the mode IsStallSampling() tests)
  // and --capture-assembly. Checked before MPI rank gating, so all ranks agree.
  if (utils::GetEnv("VTUNE_LITE_SkipDefAnalysis") == "1" && !IsStallSampling() &&
      utils::GetEnv("VTUNE_LITE_CaptureAssembly") != "1") {
    std::cerr << "[ERROR] Option --skip-def-analysis requires EU stall sampling (--stall-sampling, or -k -g EuStallSampling) or --capture-assembly" << std::endl;
    return kParseErrorReported;
  }

  if (st.stall_sampling_ || st.metric_sampling_) {
    auto my_MPI_rank = (utils::GetEnv("PMI_RANK").empty()) ? utils::GetEnv("PMIX_RANK") : utils::GetEnv("PMI_RANK");
    if (!my_MPI_rank.empty()) {
      if (st.ranks_to_sample_.empty()) {
        std::cout << "[WARNING] MPI ranks to sample are not specified" << std::endl;
      }
      else {
        int my_MPI_rank_ = -1;
        if (!ToInt(my_MPI_rank, my_MPI_rank_)) {
          std::cerr << "[ERROR] MPI rank (" << my_MPI_rank << ") is not a number" << std::endl;
          return -1;
        }
        if (st.ranks_to_sample_.find(my_MPI_rank_) == st.ranks_to_sample_.end()) {
          // turn off sampling on this rank
          st.stall_sampling_ = false;
          st.metric_sampling_ = false;
          // reset VTUNE_LITE_KernelMetrics
          utils::SetEnv("VTUNE_LITE_KernelMetrics", "");
          // ignore devices to samples
          st.devices_to_sample_present_ = false;
        }
      }
    }

    if (st.devices_to_sample_present_) {
      // Need to initialize L0 now to get the device list
      SetTracingEnvironment();
      SetSysmanEnvironment();
      if (utils::GetEnv("VTUNE_LITE_MetricQuery") == "1" || utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1") {
        SetProfilingEnvironment();
      }
      if (!InitializeL0()) {
        return -1;
      }
      auto device_list = GetDeviceList();
      auto device_count = device_list.size();
      if (device_count == 0) {
        std::cerr << "[ERROR] No Level Zero devices found" << std::endl;
        return -1;
      }
      std::string s;
      for (const auto &device_no : st.devices_to_sample_) {
        if ((0 <= device_no) && (device_no < device_count)) {
          if (s.length() == 0) {
            s = std::to_string(device_no);
          } else {
            s += "," + std::to_string(device_no);
          }
        } else {
          std::cout << "[WARNING] Given device to sample (" << device_no << ") does not exist. Ignoring." << std::endl;
        }
      }
      if (s.length() > 0) {
        utils::SetEnv("VTUNE_LITE_DevicesToSample", s.c_str());
      } else {
        std::cout << "[WARNING] Given devices to sample resulted in an empty device list. Skipping metric sampling." << std::endl;
        utils::SetEnv("VTUNE_LITE_KernelMetrics", "");
      }
    }
  }

  if (utils::GetEnv("VTUNE_LITE_MetricQuery") == "1") {
    if (utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1") {
      std::cerr << "[ERROR] Hardware performance metric query mode cannot be used together with time-based mode" << std::endl;
      return -1;
    }
  }

  // Resolve --capture-assembly now that the metric flags are final. It is a no-op with stall
  // sampling (--stall-sampling or -k -g EuStallSampling), whose report already writes the sampled
  // kernels' assembly, and off when -k was turned off on this MPI rank or for lack of devices to sample.
  if (utils::GetEnv("VTUNE_LITE_CaptureAssembly") == "1" &&
      (IsStallSampling() ||
       (utils::GetEnv("VTUNE_LITE_MetricQuery") != "1" && utils::GetEnv("VTUNE_LITE_KernelMetrics") != "1"))) {
    utils::SetEnv("VTUNE_LITE_CaptureAssembly", "");
  }

  // --skip-def-analysis is read only here, in the launcher, where the kernels are disassembled
  // after the run. Validated above, before the rank gating; it applies only while kernels are
  // still disassembled on this rank. Then it is taken out of the environment, so that a
  // vtune-lite the application starts does not inherit it and reject its own command line.
  SkipDefAnalysis() = utils::GetEnv("VTUNE_LITE_SkipDefAnalysis") == "1" &&
                      (IsStallSampling() || utils::GetEnv("VTUNE_LITE_CaptureAssembly") == "1");
  utils::SetEnv("VTUNE_LITE_SkipDefAnalysis", "");

  if ((utils::GetEnv("VTUNE_LITE_MetricQuery") == "1") || (utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1")) {
    if (NeedsImplicitDeviceTiming()) {
      utils::SetEnv("VTUNE_LITE_DeviceTiming", "1");
    }

    // default metric group is "ComputeBasic" unless a metric config file is given
    if (utils::GetEnv("VTUNE_LITE_MetricGroup").empty() && utils::GetEnv("VTUNE_LITE_MetricConfig").empty()) {
      utils::SetEnv("VTUNE_LITE_MetricGroup", "ComputeBasic");
    }

    // Check the metric config file before the application starts; device-specific
    // checks (names, valid parameter values) happen when the metric groups are created.
    std::string metric_config = utils::GetEnv("VTUNE_LITE_MetricConfig");
    if (!metric_config.empty()) {
      std::string error;
      if (metric_config::Load(metric_config, metric_config::CountGroups(utils::GetEnv("VTUNE_LITE_MetricGroup")), error) == nullptr) {
        std::cerr << "[ERROR] Invalid metric configuration file: " << error << std::endl;
        return kParseErrorReported;
      }
    }

    // default sampling interval is DEFAULT_SAMPLING_INTERVAL_US
    // does not hurt to set VTUNE_LITE_SamplingInterval in query mode
    if (utils::GetEnv("VTUNE_LITE_SamplingInterval").empty()) {
      utils::SetEnv("VTUNE_LITE_SamplingInterval", DEFAULT_SAMPLING_INTERVAL_US_STR);
    }
  }

  if (!utils::GetEnv("VTUNE_LITE_SamplingInterval").empty() || !utils::GetEnv("VTUNE_LITE_MetricGroup").empty()) {
    if (utils::GetEnv("VTUNE_LITE_DeviceTiming").empty() && utils::GetEnv("VTUNE_LITE_ChromeKernelLogging").empty() && utils::GetEnv("VTUNE_LITE_ChromeDeviceLogging").empty()) {
      std::cerr << "[ERROR] No time-based hardware performance metric sampling option (-k/--stall-sampling) specified" << std::endl;
    }
  }

  if (utils::GetEnv("VTUNE_LITE_ChromeEventBufferSize").empty()) {
    utils::SetEnv("VTUNE_LITE_ChromeEventBufferSize", "-1");  // does not hurt to set to default even if chrome logging is not enabled
  }
  // Only validated here; the collector reads the value from the environment.
  int chrome_event_buffer_size = -1;
  if (!ParseChromeEventBufferSize(utils::GetEnv("VTUNE_LITE_ChromeEventBufferSize"), chrome_event_buffer_size)) {
    std::cerr << "[ERROR] Chrome event buffer size (" << utils::GetEnv("VTUNE_LITE_ChromeEventBufferSize") << ") is invalid" << std::endl;
    return -1;
  }

  if (!utils::GetEnv("VTUNE_LITE_UseResultDirectory").empty() && utils::GetEnv("VTUNE_LITE_UseResultDirectory") == "1") {
    if ((!utils::GetEnv("VTUNE_LITE_TraceOutputDirPath").empty()) || !utils::GetEnv("VTUNE_LITE_LogToFile").empty()) {
        std::cerr << "[ERROR] Option --result-dir cannot be used together with --output-dir-path or --output." << std::endl;
      return -1;
    }
  }

  std::string include_kernels_file = utils::GetEnv("VTUNE_LITE_IncludeKernelsFile");
  if (!include_kernels_file.empty()) {
      if (!CXX_STD_FILESYSTEM_NAMESPACE::exists(CXX_STD_FILESYSTEM_NAMESPACE::path(include_kernels_file))) {
          std::cerr << "[ERROR] Include kernels file does not exist: " << include_kernels_file << std::endl;
          return -1;
      }
  }
  std::string exclude_kernels_file = utils::GetEnv("VTUNE_LITE_ExcludeKernelsFile");
  if (!exclude_kernels_file.empty()) {
      if (!CXX_STD_FILESYSTEM_NAMESPACE::exists(CXX_STD_FILESYSTEM_NAMESPACE::path(exclude_kernels_file))) {
          std::cerr << "[ERROR] Filter-out file does not exist: " << exclude_kernels_file << std::endl;
          return -1;
      }
  }
  if (st.show_metric_list_ || st.gen_metric_config_ != nullptr) {
    SetProfilingEnvironment(); // enable ZET_ENABLE_METRICS
    std::string value = utils::GetEnv("VTUNE_LITE_DeviceId");
    uint32_t device_id = 0;
    if (!ParseDeviceIndex(value, device_id)) {
      std::cerr << "[ERROR] Device id (" << value << ") is invalid" << std::endl;
      return -1;
    }
    if (st.show_metric_list_ && !PrintMetricList(device_id)) {
      return -1;
    }
    if (st.gen_metric_config_ != nullptr && !GenMetricConfig(device_id, st.gen_metric_config_)) {
      return kParseErrorReported;
    }
    return 0;
  }


  // __itt_pause()/__itt_resume()/__itt_detach() support always enabled.
  // On Linux the LD_PRELOAD'd collector resolves the bare SONAME. On Windows
  // the collector DLL is not on the default DLL search path, so this must be
  // the FULL path to vtune_lite_tool.dll -- set from main() once lib_path is
  // resolved (see below).
#ifndef _WIN32
  utils::SetEnv("INTEL_LIBITTNOTIFY64", "libvtune_lite_tool.so");
#endif /* _WIN32 */

  return st.app_index_;
}

ZeMetricProfiler *EnableProfiling(uint32_t app_pid, char *dir, std::string& logfile, bool idle_sampling) {
#if BUILD_WITH_L0
  if (!InitializeL0()) {
    return nullptr;
  } else {
    return ZeMetricProfiler::Create(app_pid, dir, logfile, idle_sampling, utils::GetEnv("VTUNE_LITE_DevicesToSample"));
  }
#else /* BUILD_WITH_L0 */
  return nullptr;
#endif /* BUILD_WITH_L0 */
}

void DisableProfiling() {
  ZeMetricProfiler* profiler = metric_profiler.exchange(nullptr);
  if (profiler != nullptr) {
    delete profiler;
  }
}

#ifndef _WIN32
// The forked process whose exit status vtune-lite exits with, or 0 for none; and that
// status once it is reaped, as a shell reports it (128 + signal for a signal).
static pid_t reported_child = 0;
static int reported_exit_code = 0;

// waitpid(-1, ..., options), noting reported_child's exit status if it is the one reaped.
// Returns what waitpid() returns.
static pid_t ReapChild(int options) {
  int status = 0;
  const pid_t pid = waitpid(-1, &status, options);
  if (pid > 0 && pid == reported_child) {
    if (WIFEXITED(status)) {
      reported_exit_code = WEXITSTATUS(status);
    } else if (WIFSIGNALED(status)) {
      reported_exit_code = 128 + WTERMSIG(status);
    }
  }
  return pid;
}

static void TerminateProcess(pid_t pid) {
  if (pid <= 0) {
    return;
  }

  if (kill(pid, SIGINT) != 0) {
    // Already terminated
    return;
  }

  usleep(1000 * 1000);

  auto r = waitpid(pid, nullptr, WNOHANG);
  if ((r == pid) || (r == -1)) {
    // Already terminated
    return;
  }

  if (kill(pid, SIGTERM) != 0) {
    // Already terminated
    return;
  }

  usleep(1000 * 1000);

  r = waitpid(pid, nullptr, WNOHANG);
  if ((r == pid) || (r == -1)) {
    // Already terminated
    return;
  }

  kill(pid, SIGKILL);
  waitpid(pid, nullptr, 0);
}
#endif /* _WIN32 */

#ifdef _WIN32
// Build SECURITY_ATTRIBUTES giving full access to the current user (plus SYSTEM and
// Administrators). Windows counterpart of mkdtemp()'s mode 0700.
static bool BuildOwnerOnlySecurityAttributes(SECURITY_ATTRIBUTES& sa, PSECURITY_DESCRIPTOR& sd) {
  sd = nullptr;

  HANDLE token = nullptr;
  if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) {
    return false;
  }

  DWORD size = 0;
  GetTokenInformation(token, TokenUser, nullptr, 0, &size);
  if (size == 0) {
    CloseHandle(token);
    return false;
  }

  std::vector<unsigned char> buffer(size);
  if (!GetTokenInformation(token, TokenUser, buffer.data(), size, &size)) {
    CloseHandle(token);
    return false;
  }
  CloseHandle(token);

  LPSTR sid_string = nullptr;
  if (!ConvertSidToStringSidA(reinterpret_cast<PTOKEN_USER>(buffer.data())->User.Sid, &sid_string)) {
    return false;
  }

  // D:P                 -- protected DACL, do not inherit ACEs from the parent
  // (A;OICI;FA;;;SY/BA) -- full access for SYSTEM and Administrators, like the
  //                        user's own Temp folder, so cleanup tools still work
  // (A;OICI;FA;;;<sid>) -- allow full access to this user, inherited by children
  std::string sddl = std::string("D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;") +
                     sid_string + ")";
  LocalFree(sid_string);

  if (!ConvertStringSecurityDescriptorToSecurityDescriptorA(sddl.c_str(), SDDL_REVISION_1, &sd,
                                                            nullptr)) {
    return false;
  }

  sa.nLength = sizeof(sa);
  sa.lpSecurityDescriptor = sd;
  sa.bInheritHandle = FALSE;
  return true;
}

// True if the volume enforces ACLs (FILE_PERSISTENT_ACLS). FAT/exFAT do not.
static bool VolumeSupportsAcls(const char *path) {
  char root[MAX_PATH];
  if (!GetVolumePathNameA(path, root, static_cast<DWORD>(sizeof(root)))) {
    return false;
  }
  DWORD flags = 0;
  if (!GetVolumeInformationA(root, nullptr, 0, nullptr, nullptr, &flags, nullptr, 0)) {
    return false;
  }
  return (flags & FILE_PERSISTENT_ACLS) != 0;
}

// Windows analogue of mkdtemp(): a private temp directory with a random name and
// an owner-only DACL. The name must not be predictable (e.g. the PID), or the
// profiled app could pre-create or redirect it. Returns a malloc'd path that
// TearDown() frees.
static char *CreatePrivateTempDir(const char *tpath) {
  // No ACLs here (e.g. FAT/exFAT). The random name still stops the child from
  // guessing the path, so warn and continue, like mkdtemp() on Linux.
  if (!VolumeSupportsAcls(tpath)) {
    std::cerr << "[WARNING] " << tpath
              << " does not support file permissions (e.g. FAT/exFAT); "
                 "the temporary data folder will not be private." << std::endl;
  }

  SECURITY_ATTRIBUTES sa;
  PSECURITY_DESCRIPTOR sd = nullptr;
  if (!BuildOwnerOnlySecurityAttributes(sa, sd)) {
    std::cerr << "[ERROR] Failed to build security descriptor for temporary data folder."
              << std::endl;
    return nullptr;
  }

  char *result = nullptr;
  for (int attempt = 0; attempt < 16; ++attempt) {
    unsigned char rnd[12];    // 96 bits of entropy
    if (BCryptGenRandom(nullptr, rnd, sizeof(rnd), BCRYPT_USE_SYSTEM_PREFERRED_RNG) != 0) {
      std::cerr << "[ERROR] Failed to generate a random name for the temporary data folder."
                << std::endl;
      break;
    }

    char suffix[2 * sizeof(rnd) + 1];
    for (size_t i = 0; i < sizeof(rnd); ++i) {
      snprintf(suffix + 2 * i, 3, "%02x", rnd[i]);
    }

    std::string candidate = std::string(tpath) + "\\.data." + suffix;

    // Fails if the directory already exists, so a pre-created one is never adopted.
    if (CreateDirectoryA(candidate.c_str(), &sa)) {
      // TearDown() free()s this.
      result = _strdup(candidate.c_str());
      UniMemory::ExitIfOutOfMemory(result);
      break;
    }

    if (GetLastError() != ERROR_ALREADY_EXISTS) {
      break;    // a real error, not a name collision
    }
    // Name already exists; try another.
  }

  if (sd != nullptr) {
    LocalFree(sd);
  }
  return result;
}
#endif /* _WIN32 */

static char *data_dir = nullptr;
// Set when a followed child is still running at exit: its data files must survive.
static bool keep_data_dir = false;

void TearDown() {
  if (data_dir == nullptr) {
    return;
  }
  if (keep_data_dir) {
    std::cerr << "[WARNING] " << data_dir << " is kept because a child process is still running. Please remove it manually." << std::endl;
  } else if (CXX_STD_FILESYSTEM_NAMESPACE::exists(CXX_STD_FILESYSTEM_NAMESPACE::path(data_dir))) {
    for (const auto& e: CXX_STD_FILESYSTEM_NAMESPACE::directory_iterator(CXX_STD_FILESYSTEM_NAMESPACE::path(data_dir))) {
      CXX_STD_FILESYSTEM_NAMESPACE::remove_all(e.path());
    }
    if (!CXX_STD_FILESYSTEM_NAMESPACE::remove(CXX_STD_FILESYSTEM_NAMESPACE::path(data_dir))) {
      std::cerr << "[WARNING] " << data_dir << " is not removed. Please manually remove it." << std::endl;
    }
  }
#ifdef _WIN32
  free(data_dir);
#endif /* _WIN32 */
  data_dir = nullptr;

  if (!utils::GetEnv("VTUNE_LITE_Session").empty()) {
    UniController::ReleaseTemporalControl();
#ifdef _WIN32
    if (utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1" || utils::GetEnv("VTUNE_LITE_MetricQuery") == "1") {
#else /* _WIN32 */
    if (utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1" || utils::GetEnv("VTUNE_LITE_ChromeKmdLogging") == "1") {
#endif /* _WIN32 */
      UniController::ReleaseMetricFlushControl();
    }
  } else if (utils::GetEnv("VTUNE_LITE_StartPaused") == "1" &&
             utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1") {
    // Nameless start-paused session created the flush control above;
    // release it here (no-op if it was never created).
    UniController::ReleaseMetricFlushControl();
  }

  if ((utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1")) {
    UniController::ReleaseMetricSamplingControl();
  }
}

void CleanUp(int sig) {
  // Stopping the metric profiler joins its sampling threads, which is only safe
  // on the main thread. SIGINT/SIGTERM are blocked in those threads (see
  // EnableProfiling() in main()), so on Linux they run here on the main thread;
  // on Windows SIGINT runs on a thread of its own. Faults (SIGSEGV, SIGABRT...)
  // run on the faulting thread and may hold locks the shutdown needs, so they
  // only tear down.
  if (sig == SIGINT || sig == SIGTERM) {
    DisableProfiling();
  }
  TearDown();
  _Exit(-1);
}


// One `"label": [...],` line of the --result-dir config log.
//   label      the key, e.g. "vtune_lite_args"
//   arr        nullptr-terminated strings, e.g. argv
//   start_idx  the first element to write
// Returns the line, each element escaped as a JSON string.
static std::string StringifyJsonArray(const char* label, char* const* arr, size_t start_idx = 0) {
  std::string json = std::string("  ") + JsonString(label) + ": [";
  bool first = true;
  for (size_t i = start_idx; arr[i] != nullptr; ++i) {
    if (!first) json += ", ";
    json += JsonString(arr[i]);
    first = false;
  }
  json += "],\n";
  return json;
}

// Build the "device" line for the config log by querying the GPU device
// directly, so downstream tooling (e.g. the VS Code extension picking a
// metric-view config) knows the exact hardware even when analysis runs on a
// different machine than capture. Returns "" when no GPU/Level Zero is
// available -- this runs before the app is exec'd and must never abort a
// capture, so every Level Zero status is checked and no path asserts. It carries
// ground truth (device name + PCI id); mapping the PCI id to a HW family is
// left to the consumer.
static std::string StringifyDevice() {
  // Level Zero latches these at the first zeInit(), which is now this one --
  // ahead of where main() sets them. Without ZET_ENABLE_METRICS a metric run
  // would come up with metrics disabled and later fail to enumerate metric
  // groups. Setting them twice is harmless.
  SetSysmanEnvironment();
  if (utils::GetEnv("VTUNE_LITE_MetricQuery") == "1" ||
      utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1") {
    SetProfilingEnvironment();
  }
  // Silent, guarded init: unlike InitializeL0() this must not print anything,
  // because a plain (non-metrics) --result-dir capture would otherwise emit a
  // spurious "Failed to initialize Level Zero" line on hosts where the perf
  // paranoid sysctl blocks L0. If L0 is unavailable we simply omit the field.
  if (!ZE_HAVE_FUNC(zeInit) ||
      ZE_FUNC(zeInit)(ZE_INIT_FLAG_GPU_ONLY) != ZE_RESULT_SUCCESS) {
    return "";
  }
  // Enumerate locally instead of calling GetGpuDevice(): that helper, and the
  // GetDriverList/GetDeviceList it builds on, VTUNE_LITE_ASSERT on every Level Zero
  // status. Any driver that errored here would then abort the capture -- the
  // opposite of this function's contract. Everything below checks return codes.
  uint32_t driver_count = 0;
  if (!ZE_HAVE_FUNC(zeDriverGet) ||
      ZE_FUNC(zeDriverGet)(&driver_count, nullptr) != ZE_RESULT_SUCCESS ||
      driver_count == 0) {
    return "";
  }
  std::vector<ze_driver_handle_t> drivers(driver_count, nullptr);
  if (ZE_FUNC(zeDriverGet)(&driver_count, drivers.data()) != ZE_RESULT_SUCCESS) {
    return "";
  }

  // Name the device being sampled: the first of --devices-to-sample, which
  // FinalizeParse has already validated into VTUNE_LITE_DevicesToSample. Indices
  // match vtune-lite's own, since the GPU_ONLY zeInit above leaves this walking the
  // same devices in the same order. Anything unusable falls back to the first
  // device; strtoul, because stoul throws on a huge value and would abort the run.
  size_t wanted = 0;
  const std::string devices_env = utils::GetEnv("VTUNE_LITE_DevicesToSample");
  if (!devices_env.empty()) {
    const std::string first = devices_env.substr(0, devices_env.find(','));
    if (!first.empty() && IsNumericString(first)) {
      wanted = std::strtoul(first.c_str(), nullptr, 10);
    }
  }

  std::vector<ze_device_properties_t> gpus;
  for (auto driver : drivers) {
    uint32_t device_count = 0;
    if (!ZE_HAVE_FUNC(zeDeviceGet) ||
        ZE_FUNC(zeDeviceGet)(driver, &device_count, nullptr) != ZE_RESULT_SUCCESS ||
        device_count == 0) {
      continue;
    }
    std::vector<ze_device_handle_t> devices(device_count, nullptr);
    if (ZE_FUNC(zeDeviceGet)(driver, &device_count, devices.data()) != ZE_RESULT_SUCCESS) {
      continue;
    }
    for (auto device : devices) {
      ze_device_properties_t props{ZE_STRUCTURE_TYPE_DEVICE_PROPERTIES, };
      if (ZE_FUNC(zeDeviceGetProperties)(device, &props) == ZE_RESULT_SUCCESS &&
          props.type == ZE_DEVICE_TYPE_GPU) {
        gpus.push_back(props);
      }
    }
  }
  if (gpus.empty()) {
    return "";
  }
  const ze_device_properties_t& chosen = gpus[wanted < gpus.size() ? wanted : 0];

  char pci_id[8];
  std::snprintf(pci_id, sizeof(pci_id), "0x%04X", chosen.deviceId & 0xFFFF);
  return std::string("  \"device\": { \"name\": ") + JsonString(chosen.name) +
         ", \"pci_id\": \"" + pci_id + "\" },\n";
}

void CreateConfigLog(const std::string& vtune_lite_version, const std::vector<char*>& vtune_lite_args, const std::vector<char*>& app_args) {
  std::string value = utils::GetEnv("VTUNE_LITE_UseResultDirectory");
  if (!value.empty() && value == "1") {
    LoggerFactory* logger_factory = LoggerFactory::Create();
    std::shared_ptr<UniLogger> config_logger = logger_factory->GetLogger(LOGGER_TYPE_CONFIG, true, true);

    config_logger->Log("{ \"vtune-lite version\": \"" + vtune_lite_version + "\",\n");
    config_logger->Log("  \"app\": " + JsonString(app_args[0]) + ",\n");
    config_logger->Log(StringifyJsonArray("vtune_lite_args", vtune_lite_args.data()));
    config_logger->Log(StringifyJsonArray("app_args", app_args.data(), 1));
    config_logger->Log("  \"Host\": " + JsonString(GetHostName()) + ",\n");
    config_logger->Log(StringifyDevice());
    config_logger->Log("  \"pid\": \"" + std::to_string(utils::GetPid()) + "\"\n");
    config_logger->Log("}\n");
    config_logger->Flush();
  }
}

// ---------------------------------------------------------------------------
// Raw KMD trace (bpftrace output): tid,event,timestamp,duration[,data]
// ---------------------------------------------------------------------------

// true if s is a non-empty string of ASCII decimal digits: the form the KMD trace
// script writes thread ids, timestamps and durations in.
static bool IsDecimal(const std::string& s) { return !s.empty() && IsDigits(s); }

// One event of the raw KMD trace (--chrome-kmd-logging), as the bpftrace script
// writes it: tid,event,timestamp,duration[,data]
//   tid_        the kernel thread id
//   name_       the kernel function
//   timestamp_  boot-time timestamp of the start, in ns
//   duration_   duration, in ns
//   data_       optional data after the duration, possibly with commas
struct KmdEvent {
  uint64_t tid_ = 0;
  std::string name_;
  uint64_t timestamp_ = 0;
  uint64_t duration_ = 0;
  std::string data_;
};

// Parses one line of the raw KMD trace into event.
//   line   the line, with or without a trailing \r
//   event  receives the event
// Returns false if the line has fewer than four fields, or tid, timestamp or
// duration is not decimal digits or does not fit 64 bits; such lines are other
// output of the bpftrace script, not events.
static bool ParseKmdLine(std::string line, KmdEvent& event) {
  if (!line.empty() && line.back() == '\r') {
    line.pop_back();
  }
  const size_t p1 = line.find(',');
  const size_t p2 = (p1 == std::string::npos) ? p1 : line.find(',', p1 + 1);
  const size_t p3 = (p2 == std::string::npos) ? p2 : line.find(',', p2 + 1);
  if (p3 == std::string::npos) {
    return false;
  }
  const std::string tid = line.substr(0, p1);
  const std::string ts = line.substr(p2 + 1, p3 - p2 - 1);
  std::string dur = line.substr(p3 + 1);
  event.data_.clear();
  const size_t p4 = dur.find(',');
  if (p4 != std::string::npos) {
    event.data_ = dur.substr(p4 + 1);
    dur = dur.substr(0, p4);
  }
  // tid is written unquoted, and ts/dur are unsigned, so all three must be decimal.
  if (!IsDecimal(tid) || !IsDecimal(ts) || !IsDecimal(dur)) {
    return false;
  }
  try {
    event.tid_ = std::stoull(tid);
    event.timestamp_ = std::stoull(ts);
    event.duration_ = std::stoull(dur);
  } catch (...) {
    return false;
  }
  event.name_ = line.substr(p1 + 1, p2 - p1 - 1);
  return true;
}

// Reads the next event of the raw KMD trace into event, skipping lines that are not
// one (other output of the bpftrace script).
//   in     the raw trace
//   event  receives the event
// Returns false at the end of the input.
static bool ReadKmdEvent(std::istream& in, KmdEvent& event) {
  std::string line;
  while (std::getline(in, line)) {
    if (ParseKmdLine(line, event)) {
      return true;
    }
  }
  return false;
}

// The Chrome trace event (a complete "X" event on pid 0) for a KMD event.
//   event   the event
//   ts_us   its start, already converted to epoch time in us, fractional
//   dur_us  its duration, already converted to us, fractional (a 500 ns
//           event is 0.5)
// Returns the JSON object; the name and data are escaped, so it is valid JSON for
// any input line.
static std::string KmdEventToJson(const KmdEvent& event, double ts_us, double dur_us) {
  std::string str = "{";
  str += "\"ph\": \"X\"";
  str += ", \"tid\": " + std::to_string(event.tid_);
  str += ", \"pid\": 0";
  if (!event.name_.empty()) {
    str += ", \"name\": " + JsonString(event.name_);
  }
  str += ", \"cat\": \"os_op\"";
  str += ", \"ts\": " + std::to_string(ts_us);
  str += ", \"dur\": " + std::to_string(dur_us);
  if (!event.data_.empty()) {
    str += ", \"args\": {\"data\": " + JsonString(event.data_) + "}";
  }
  str += "}";
  return str;
}

static void DumpKmdTraceData(std::string& raw_data_file) {
  std::ifstream inf = std::ifstream(raw_data_file);
  if (!inf.is_open()) {
    std::cerr << "[ERROR] Failed to open raw kernel/kmd tracing date file" << std::endl;
    return;
  }

  UniTimer::StartUniTimer();  // need the timer to get the epoch time of system boot and difference between boot time and monotonic time

  LoggerFactory* logger_factory = LoggerFactory::Create();
  std::shared_ptr<UniLogger> oskmd_logger = logger_factory->GetLogger(LOGGER_TYPE_KMD_TRACE, true, true);
  if (oskmd_logger == nullptr) {
    std::cerr << "[ERROR] Failed to create kernel/kmd trace file" << std::endl;
    return;
  }

  oskmd_logger->Log("{ \"traceEvents\":[\n");

  std::string str("{\"ph\": \"M\", \"name\": \"process_name\", \"pid\": 0,");  // 0 as dummy process id

  str += "\"args\": {\"name\": \"";

  std::string host = GetHostName();

  if (logger_factory->GetRank().empty()) {
    str += "HOST-OS-KMD<" + host + ">\"}}";
  }
  else {
    str += "RANK " + logger_factory->GetRank() + " HOST-OS-KMD<" + host + ">\"}}";
  }

  oskmd_logger->Log(str);
  oskmd_logger->Log(",\n" + UniTimer::TraceTsBaseMetadataJson(0));

  KmdEvent event;
  while (ReadKmdEvent(inf, event)) {
    str = ",\n" + KmdEventToJson(
        event,
        UniTimer::GetEpochTimeInUs(UniTimer::GetHostTimestampFromBootTimestamp(event.timestamp_)),
        UniTimer::GetTimeInUs(event.duration_));
    oskmd_logger->Log(str);
  }

  oskmd_logger->Log("\n]}");
  oskmd_logger->Flush();

  std::cerr << "[INFO] KMD profiling data are stored in " << oskmd_logger->GetLogFileName() << std::endl;
}

// The fuzz targets include this file to reach its parsers, and bring their own main.
#ifndef VTUNE_LITE_FUZZ
#if BUILD_WITH_XPTI && !defined(_WIN32)
// Export the name the SYCL runtime loads the XPTI dispatcher under. oneAPI
// 2026.2 gave libxptifw a SOVERSION, so a runtime-only install ships only
// libxptifw.so.1 while 2026.1 ships only libxptifw.so. Look over the
// LD_LIBRARY_PATH the child is about to receive (the launcher's own loader
// search path was fixed at startup and misses e.g. the appended
// $VIRTUAL_ENV/lib), then fall back to the loader for ld.so.cache and the
// default directories. A value already in the environment is respected.
static void SetXptiDispatcher() {
  if (utils::GetEnv("XPTI_TRACE_ENABLE") != "1" ||
      !utils::GetEnv("XPTI_FRAMEWORK_DISPATCHER").empty()) {
    return;
  }

  static const char* const candidates[] = {"libxptifw.so", "libxptifw.so.1"};

  for (const std::string& dir : utils::SplitString(utils::GetEnv("LD_LIBRARY_PATH"), ':')) {
    if (dir.empty()) {
      continue;
    }
    for (const char* name : candidates) {
      if (access((dir + "/" + name).c_str(), R_OK) == 0) {
        utils::SetEnv("XPTI_FRAMEWORK_DISPATCHER", name);
        return;
      }
    }
  }

  for (const char* name : candidates) {
    void* handle = dlopen(name, RTLD_LAZY | RTLD_LOCAL);
    if (handle != nullptr) {
      dlclose(handle);
      utils::SetEnv("XPTI_FRAMEWORK_DISPATCHER", name);
      return;
    }
  }

  std::cerr << "[WARNING] XPTI dispatcher (libxptifw.so or libxptifw.so.1) not found on the library path; "
               "SYCL runtime tracing will be unavailable" << std::endl;
  utils::SetEnv("XPTI_FRAMEWORK_DISPATCHER", candidates[0]);
}
#endif /* BUILD_WITH_XPTI && !_WIN32 */

int main(int argc, char *argv[]) {
  if (argc < 2) {
    Usage(argv[0]);
    return 0;
  }

#if !defined(_WIN32) && (defined(__gnu_linux__) || defined(__unix__))
  struct rlimit	rlim;
  rlim.rlim_cur = RLIM_INFINITY;
  rlim.rlim_max = RLIM_INFINITY;
  if (setrlimit(RLIMIT_STACK, &rlim)) {
    // cannot set stack size to unlimited
    // set soft limit to the same as hard limit
    getrlimit(RLIMIT_STACK, &rlim);
    rlim.rlim_cur = rlim.rlim_max;
    setrlimit(RLIMIT_STACK, &rlim);
  }

#endif /* !defined(_WIN32) && (defined(__gnu_linux__) || defined(__unix__)) */

  std::string executable_path = utils::GetExecutablePath();

  bool use_ld_lib_path = false;
  bool collector_found = true;
  std::string lib_path = executable_path + LIB_VTUNE_LITE_TOOL_NAME;
  FILE *fp;
#ifdef _WIN32
  errno_t err = fopen_s(&fp, lib_path.c_str(), "rb");
  if (err != 0 || fp == nullptr) {
    lib_path = executable_path + "/../" VTUNE_LITE_INSTALL_LIBDIR "/" + LIB_VTUNE_LITE_TOOL_NAME;
    err = fopen_s(&fp, lib_path.c_str(), "rb");
    if (err != 0 || fp == nullptr) {
      // Keep lib_path fully qualified; never inject a bare name (the target would
      // resolve it via its own search order, CWE-427). Reported after ParseArgs so
      // --help/--version/--pause etc. still work on an incomplete install.
      collector_found = false;
    } else {
      fclose(fp);
    }
  } else {
    fclose(fp);
  }
#else /* _WIN32 */
  fp = fopen(lib_path.c_str(), "rb");
  if (fp == nullptr) {
      lib_path = executable_path + "/../" VTUNE_LITE_INSTALL_LIBDIR "/" + LIB_VTUNE_LITE_TOOL_NAME;
      fp = fopen(lib_path.c_str(), "rb");
      if (fp == nullptr) {
        use_ld_lib_path = true;
        lib_path = LIB_VTUNE_LITE_TOOL_NAME;
      } else {
          fclose(fp);
      }
  } else {
      fclose(fp);
  }
#endif /* _WIN32 */

#ifdef _WIN32
  // The static ittnotify in the target app loads the collector named by
  // INTEL_LIBITTNOTIFY64 via LoadLibrary. On Windows vtune_lite_tool.dll is not
  // on the default DLL search path, so pass the full resolved path; otherwise
  // the load fails and __itt_pause/resume/detach silently no-op. (Linux sets
  // the bare SONAME in ParseArgs.)
  utils::SetEnv("INTEL_LIBITTNOTIFY64", lib_path.c_str());
#endif /* _WIN32 */

#if BUILD_WITH_MPI
  std::string mpi_interceptor_path = executable_path + LIB_VTUNE_LITE_MPI_NAME;
  if (use_ld_lib_path) {
    mpi_interceptor_path = LIB_VTUNE_LITE_MPI_NAME;
  } else {
    fp = fopen(mpi_interceptor_path.c_str(), "rb");
    if (fp == nullptr) {
      mpi_interceptor_path = executable_path + "/../" VTUNE_LITE_INSTALL_LIBDIR "/" + LIB_VTUNE_LITE_MPI_NAME;
      fp = fopen(mpi_interceptor_path.c_str(), "rb");
      if (fp == nullptr) {
        std::cerr << "[ERROR] Library " << mpi_interceptor_path << " cannot be found or opened. " << std::endl;
        return -1;
      }
      else {
        fclose(fp);
      }
    } else {
      fclose(fp);
    }
  }
#endif /* BUILD_WITH_MPI */

  // Set vtune-lite version
  auto vtune_lite_version =  std::string(VTUNE_LITE_VERSION) + " (" +  std::string(COMMIT_HASH) + ")";
  utils::SetEnv("VTUNE_LITE_VERSION", vtune_lite_version.c_str());

  int app_index = ParseArgs(argc, argv);
  if (app_index <= 0 || app_index >= argc) {
    if (app_index >= argc) {
      std::cerr << "[ERROR] Application is missing" << std::endl;
      Usage(argv[0]);
    } else if (app_index < 0 && app_index != kParseErrorReported) {
      std::cerr << "[ERROR] Invalid command line" << std::endl;
      Usage(argv[0]);
    }
    return app_index? 1 : 0;
  }

  if (!collector_found) {
    std::cerr << "[ERROR] Installation is incomplete: " << LIB_VTUNE_LITE_TOOL_NAME
              << " was not found next to the executable or in ../" VTUNE_LITE_INSTALL_LIBDIR
              << std::endl;
    return -1;
  }

  std::vector<char*> app_args;
  std::vector<char*> vtune_lite_args;

  for (int i = 1; i < app_index; ++i) {
    vtune_lite_args.push_back(argv[i]);
  }
  vtune_lite_args.push_back(nullptr);

  for (int i = app_index; i < argc; ++i) {
    app_args.push_back(argv[i]);
  }
  app_args.push_back(nullptr);

  // The application's name, for the default metric file names (no -o). Set before any
  // LoggerFactory is created: the -k and stall reports are written here, where the
  // process name is vtune-lite, and the -q report in the application, which inherits it.
  {
    CXX_STD_FILESYSTEM_NAMESPACE::path app_path(app_args[0]);
    std::string app_name = app_path.filename().string();
#ifdef _WIN32
    // Drop the .exe extension, in any case (".EXE"), as ComputeAppName() does.
    std::string ext = app_path.extension().string();
    for (auto& c : ext) c = static_cast<char>(tolower(static_cast<unsigned char>(c)));
    if (ext == ".exe") {
      app_name = app_path.stem().string();
    }
#endif /* _WIN32 */
    utils::SetEnv("VTUNE_LITE_AppName", app_name.c_str());
  }

  CreateConfigLog(vtune_lite_version, vtune_lite_args, app_args);

  // This run's metric control id, always fresh: an id inherited from an
  // enclosing vtune-lite run must not reach this run's children.
  {
    std::string control_id;
    if (!GenerateControlId(control_id)) {
      std::cerr << "[ERROR] Failed to generate a random control id" << std::endl;
      return 1;
    }
    UniController::SetMetricControlId(control_id);
  }

  const bool named_session = !utils::GetEnv("VTUNE_LITE_Session").empty();
  // A nameless session can still be stopped from within the application via
  // __itt_detach() or by setting VTUNE_LITE_ENABLE_COLLECTION=-1 when conditional
  // collection (--start-paused) is enabled. That stop is reflected in the
  // metric-sampling shared memory, which IsSessionStopped() also inspects.
  const bool app_can_stop_collection =
      (utils::GetEnv("VTUNE_LITE_StartPaused") == "1") &&
      (utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1");
  // Collection may stop before the application exits: either externally via
  // --stop (named session) or from within the application (nameless session).
  const bool stoppable_session = named_session || app_can_stop_collection;

  // Whether the children report flushing their profile data on a stop (see
  // CreateMetricFlushControl()), so that the parent can wait for it.
  bool flush_handshake = false;
  if (named_session) {
    UniController::CreateTemporalControl(utils::GetEnv("VTUNE_LITE_Session").c_str());
    if (!utils::GetEnv("VTUNE_LITE_StartPaused").empty()) {
      UniController::TemporalPause(utils::GetEnv("VTUNE_LITE_Session").c_str());
    }
#ifdef _WIN32
    if (utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1" || utils::GetEnv("VTUNE_LITE_MetricQuery") == "1") {
#else /* _WIN32 */
    if (utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1" || utils::GetEnv("VTUNE_LITE_ChromeKmdLogging") == "1") {
#endif /* _WIN32 */
      UniController::CreateMetricFlushControl();
      flush_handshake = true;
    }
  } else if (app_can_stop_collection) {
    // Nameless start-paused session: enable the flush handshake so the
    // parent can wait for the child to flush metric data on an in-application
    // __itt_detach()/VTUNE_LITE_ENABLE_COLLECTION=-1 stop, just like a named session.
    UniController::CreateMetricFlushControl();
    flush_handshake = true;
  }

  std::string preload = utils::GetEnv("LD_PRELOAD");
  utils::SetEnv("VTUNE_LITE_LD_PRELOAD_OLD", preload.c_str());
  if (preload.empty()) {
#ifdef _WIN32
    preload = lib_path;	// lib_path is needed later
#else /* _WIN32 */
    preload = std::move(lib_path);
#endif /* _WIN32 */
  }
  else {
    preload = preload + ":" + lib_path;
  }

#if BUILD_WITH_MPI
  if (utils::GetEnv("VTUNE_LITE_ChromeMpiLogging") == "1") {
    preload = preload + ":" + mpi_interceptor_path;
    // For tracing MPI calls from oneCCL, we need to set CCL_MPI_LIBRARY_PATH
    // with vtune-lite's MPI intercepter path, because oneCCL directly picks up
    // MPI functions with dlopen/dlsym, not through the dynamic linker. Thus,
    // LD_PRELOAD would not work.
    // TODO: We have to consider a case where CCL_MPI_LIBRARY_PATH is already
    //       set. In this case, vtune-lite needs to call MPIs in the specified libs
    //       before/after ITT annotation.
    utils::SetEnv("CCL_MPI_LIBRARY_PATH", mpi_interceptor_path.c_str());
  }
#endif /* BUILD_WITH_MPI */

  std::string logfile;
  if (utils::GetEnv("VTUNE_LITE_LogToFile") == "1") {
    logfile = utils::GetEnv("VTUNE_LITE_LogFilename");
  }

  SetTracingEnvironment();
  //OpenCL and oneCCL require sysman enabled
  SetSysmanEnvironment();

  if (utils::GetEnv("VTUNE_LITE_MetricQuery") == "1" || utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1") {
    SetProfilingEnvironment();
    if ((utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1")) {
        // create shared memory for metric sampling control between the profiler and the application
        UniController::CreateMetricSamplingControl();
    }
  }

#ifndef _WIN32
  // For some environments (e.g. virtualenv), the required shared libraries may be in the virtualenv folder which is not in LD_LIBRARY_PATH.
  // To address this, we append the virtualenv lib folder to LD_LIBRARY_PATH if VIRTUAL_ENV is set.
  // It is noticed while running pytorch test apps.
  std::string virtual_env = utils::GetEnv("VIRTUAL_ENV");
  if (!virtual_env.empty()) {
    std::string ld_library_path = utils::GetEnv("LD_LIBRARY_PATH");
    // append virtualenv lib folder to LD_LIBRARY_PATH
    virtual_env = virtual_env + "/lib";
    if (ld_library_path.empty()) {
      ld_library_path = std::move(virtual_env);
    } else {
      ld_library_path = ld_library_path + ":" + virtual_env;
    }
    utils::SetEnv("LD_LIBRARY_PATH", ld_library_path.c_str());
  }

#if BUILD_WITH_XPTI
  SetXptiDispatcher();
#endif

  utils::SetEnv("LD_PRELOAD", preload.c_str());


  // With --capture-assembly, -q forks too: the kernels are disassembled here after the run,
  // since the collector carries no IGA.
  if (utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1" || !utils::GetEnv("VTUNE_LITE_ChromeKmdLogging").empty() ||
      utils::GetEnv("VTUNE_LITE_CaptureAssembly") == "1") {

    // static: data_dir points into it, and TearDown() runs after this block.
    static char pattern[] = "/tmp/tmpdir.XXXXXX";

    data_dir = mkdtemp(pattern);
    if (data_dir == nullptr) {
      std::cerr << "[ERROR] Failed to create data folder" << std::endl;
      exit(-1);
    }

    std::signal(SIGABRT, CleanUp);
    std::signal(SIGFPE, CleanUp);
    std::signal(SIGILL, CleanUp);
    std::signal(SIGINT, CleanUp);
    std::signal(SIGSEGV, CleanUp);
    std::signal(SIGTERM, CleanUp);

    std::string latch_file_name = std::string(data_dir) + "/latch.tmp";
    std::string oskmd_data_file_name = std::string(data_dir) + "/.oskmd.csv";

    utils::SetEnv("VTUNE_LITE_DataDir", data_dir);

    int child;

    child = fork();

    if (child == 0) {
      if (utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1") {
        // child process
        // wait for the profiler to be ready
        std::ifstream inf;

        inf.open(latch_file_name, std::ios_base::in);
        uint32_t t = 0;
        while (!inf.is_open() && (t < 10)) {	// wait for no more than 10s
          sleep(1);
          t += 1;
          inf.open(latch_file_name, std::ios_base::in);
        }
        if (inf.is_open()) {
          inf.close();
        }
      }

      // ready to go
      utils::SetEnv("VTUNE_LITE_DataDir", data_dir);

      int ret = 0;

      if (!utils::GetEnv("VTUNE_LITE_ChromeKmdLogging").empty()) {
        std::string cmdline(app_args[0]);

        for (int i = 1; i < app_args.size() - 1; ++i) {
          cmdline += " ";
          cmdline += app_args[i];
        }

        ret = execlp("bpftrace", "bpftrace", "-q", "-o", oskmd_data_file_name.c_str(), "-c", cmdline.c_str(), utils::GetEnv("VTUNE_LITE_ChromeKmdLogging").c_str(), nullptr);
      }
      else {
        ret = execvp(app_args[0], app_args.data());
      }

      if (ret) {
        std::cerr << "[ERROR] Failed to launch target application: " << app_args[0] << std::endl;
        Usage(argv[0]);
        std::_Exit(-1);
      }
    } else if (child > 0) {
      // parent process
      pid_t bpftrace_pid = 0; // keep bpftrace pid if KMD profiling is enabled

      if (!utils::GetEnv("VTUNE_LITE_ChromeKmdLogging").empty()) {
        bpftrace_pid = child;
      } else if (utils::GetEnv("VTUNE_LITE_KernelMetrics") != "1") {
        // Forked only for --capture-assembly: the child is the application, which -q
        // would otherwise exec, so its exit status stays vtune-lite's.
        reported_child = child;
      }
      if (utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1") {
        // Child threads ignore SIGINT/SIGTERM: the sampling threads started
        // here inherit this blocked mask, so the signals are handled on the
        // main thread, where CleanUp() can stop the profiler (which joins the
        // sampling threads). A signal raised meanwhile stays pending and is
        // delivered to the main thread when the mask is restored.
        sigset_t termination_signals, prev_mask;
        sigemptyset(&termination_signals);
        sigaddset(&termination_signals, SIGINT);
        sigaddset(&termination_signals, SIGTERM);
        pthread_sigmask(SIG_BLOCK, &termination_signals, &prev_mask);
        metric_profiler = EnableProfiling(child, data_dir, logfile, idle_sampling);
        pthread_sigmask(SIG_SETMASK, &prev_mask, nullptr);

        // create a latch file to notify the application process to proceed
        std::ofstream outf(latch_file_name, std::ios_base::out);
        if (!outf.is_open()) {
          std::cerr << "[ERROR] Failed to create profiler latch file: " << app_args[0] << std::endl;
        }
        else {
          outf.close();
        }
      }

      // Poll for session stop while waiting for child processes.
      // This allows --stop to trigger metric finalization without waiting
      // for the application to exit naturally.
      bool session_stopped = false;
      if (stoppable_session) {
        // Poll for stop signal: external --stop (named session) or an
        // in-application __itt_detach()/VTUNE_LITE_ENABLE_COLLECTION=-1 (nameless session)
        while (true) {
          // Check if child(ren) have exited
          if (ReapChild(WNOHANG) < 0) {
            // No more children (ECHILD) or error
            break;
          }
          if (UniController::IsSessionStopped()) {
            session_stopped = true;
            std::cerr << "[INFO] Stop profiling as the session is stopped" << std::endl;
            break;
          }
          // Sleep briefly before polling again
          usleep(100 * 1000);  // 100ms
        }
        if (session_stopped && !flush_handshake) {
          // Nothing to wait for: without the handshake the only collection is -q's
          // --capture-assembly data, each .kprops record flushed as it is written and
          // each module binary at module creation. Kernels created from here on are
          // not captured.
          if (ReapChild(WNOHANG) < 0) {
            session_stopped = false;
          }
        } else if (session_stopped) {
          // Give child processes some time to flush profile data
          usleep(1000 * 1000);  // 1000ms
          // Just like a namesless session if all child processes exited
          if (ReapChild(WNOHANG) < 0) {
             session_stopped = false;
          }
          else {
            // Session was stopped via --stop command
            // Stop profiling, wait for children to flush data, then compute metrics
            std::cerr << "[INFO] Wait for child process(es) to flush profile data" << std::endl;
            constexpr int kTimeoutSeconds = 5;
            constexpr int kPollIntervalMs = 100;
            const int max_iters = kTimeoutSeconds * 1000 / kPollIntervalMs;

            bool data_ready = false;
            int elapsed_ms = 0;
            for (int i = 0; i < max_iters; ++i) {
              if (ReapChild(WNOHANG) < 0) {
                // Just like a namesless session if all child processes exited
                session_stopped = false;
                data_ready = true;
                break;
              }
              // IsChildDataReadyTrusted() applies the start-of-flush grace: an early
              // ready result (the shared flush counters showing no flush in flight)
              // is not trusted until the grace elapses, so a child that has not yet
              // observed the stop and begun flushing is not skipped.
              if (UniController::IsChildDataReadyTrusted(elapsed_ms)) {
                data_ready = true;
                break;
              }

              usleep(kPollIntervalMs * 1000);
              elapsed_ms += kPollIntervalMs;
            }

            if (!data_ready) {
              std::cerr << "[WARNING] Timed out waiting for child process(es) to flush profile data after " << kTimeoutSeconds << "s. Metric output may be incomplete." << std::endl;
            }
          }
          if (bpftrace_pid && session_stopped) {
            // Exception to the "wait for the application to complete" rule
            // below: with --chrome-kmd-logging the application runs as a -c
            // grandchild of bpftrace, so once the session is stopped we stop
            // the bpftrace process here. Terminating bpftrace propagates the
            // signal to its -c grandchild, so the application process also
            // exits as a side effect.
            TerminateProcess(bpftrace_pid);
          }
        }
      } else {
        // Collection cannot be stopped before the app exits: just wait for
        // all children to exit
        while (ReapChild(0) > 0);
      }

      DisableProfiling();
      if (bpftrace_pid) {
        DumpKmdTraceData(oskmd_data_file_name);
      }
      if (utils::GetEnv("VTUNE_LITE_CaptureAssembly") == "1") {
        // Keyed to the child, as its other output (LoggerFactory::Create is a singleton).
        DumpKernelAssembly(LoggerFactory::Create(child), data_dir);
      }

      if (session_stopped) {
        // After the session stop is handled we still need to wait for the
        // parent application process to complete. Otherwise we would let the
        // application process exit prematurely, which may not be what the user
        // wants -- stopping the profiling session should not kill the workload.
        //
        // One exception: with --chrome-kmd-logging, stopping the session
        // already terminated the bpftrace process above, and because the
        // application runs as bpftrace's -c grandchild it exits along with it.
        // In that case there is nothing left to wait for here.
        while (ReapChild(0) > 0);
      }
    } else {
      std::cerr << "[ERROR] Failed to create child process" << std::endl;
      DisableProfiling();
    }
  }
  else {
    if (execvp(app_args[0], app_args.data())) {
      std::cerr << "[ERROR] Failed to launch target application: " << app_args[0] << std::endl;
      Usage(argv[0]);
      return 1;
    }
  }
#else /* _WIN32 */
  bool metrics_sampling_enabled = (utils::GetEnv("VTUNE_LITE_KernelMetrics") == "1");
  bool metrics_query_enabled = (utils::GetEnv("VTUNE_LITE_MetricQuery") == "1");

  // Without a data directory of our own, do not hand the children one inherited from
  // an outer launcher (the hook leaves its child markers there).
  if (!metrics_sampling_enabled && !metrics_query_enabled) {
    utils::SetEnv("VTUNE_LITE_DataDir", "");
  }

  // metric data collection
  if (metrics_sampling_enabled || metrics_query_enabled) {
    char tpath[MAX_PATH];
    auto tpath_length = GetTempPathA(MAX_PATH, tpath);
    if (tpath_length == 0) {
      std::cerr << "[ERROR] Path for temporary files does not exit." << std::endl;
      exit(-1);
    }

    if (!CXX_STD_FILESYSTEM_NAMESPACE::exists(CXX_STD_FILESYSTEM_NAMESPACE::path(tpath))) {
      // First check if folder for temporary files exist
      std::cerr << "[ERROR] Directory for temporary files does not exist." << std::endl;
      exit(-1);
    }

    // set data_dir for cleaning up
    // Random name (not the PID, which the profiled app can guess), owner-only DACL.
    data_dir = CreatePrivateTempDir(tpath);
    if (data_dir == nullptr) {
      std::cerr << "[ERROR] Failed to create temporary data folder." << std::endl;
      exit(-1);
    }

    std::signal(SIGABRT, CleanUp);
    std::signal(SIGFPE, CleanUp);
    std::signal(SIGILL, CleanUp);
    std::signal(SIGINT, CleanUp);
    std::signal(SIGSEGV, CleanUp);
    std::signal(SIGTERM, CleanUp);

    utils::SetEnv("VTUNE_LITE_DataDir", data_dir);
  }

  // Quote each argument so the child parses it back unchanged (CWE-88).
  std::vector<char> cmdline = utils::BuildWindowsCommandLine(app_args);

  PROCESS_INFORMATION pi = {0};
  STARTUPINFO si = {0};
  si.cb = sizeof(si);

  if (CreateProcessA(app_args[0], cmdline.data(), nullptr, nullptr, false, CREATE_SUSPENDED, nullptr, nullptr, &si, &pi)) {
    BOOL success = FALSE;
    // The job tracks the application and the children it creates (they join it
    // implicitly), so metric post-processing can wait until they all exited and
    // flushed their data. Failure is not fatal: the wait is then skipped.
    HANDLE job = nullptr;
    const bool track_children =
        utils::GetEnv("VTUNE_LITE_FollowChildProcess") != "0" && (metrics_sampling_enabled || metrics_query_enabled);
    if (track_children) {
      job = CreateJobObjectA(nullptr, nullptr);
      if (job != nullptr) {
        // Let the application keep using CREATE_BREAKAWAY_FROM_JOB; such
        // children are still followed by the hook but not waited for.
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits = {};
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_BREAKAWAY_OK;
        if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits))) {
          std::cerr << "[WARNING] Failed to allow job breakaway: " << GetLastError() << std::endl;
        }
      }
      if (job != nullptr && !AssignProcessToJobObject(job, pi.hProcess)) {
        CloseHandle(job);
        job = nullptr;
      }
    }
    do {
      // The collector signals it once Init() finishes (see tracer.cc).
      const std::string init_done_name =
        std::string(VTUNE_LITE_INIT_DONE_EVENT_PREFIX) + std::to_string(pi.dwProcessId);

      std::string inject_error;
      if (!utils::childfollow::InjectCollector(pi.hProcess, lib_path, init_done_name, inject_error)) {
        std::cerr << "[ERROR] " << inject_error << std::endl;
        break;
      }

      DWORD app_pid = pi.dwProcessId;

      if (metrics_sampling_enabled) {
        SetProfilingEnvironment();
        metric_profiler = EnableProfiling(app_pid, data_dir, logfile, idle_sampling);
      }

      ResumeThread(pi.hThread);

      if (metrics_query_enabled || metrics_sampling_enabled) {
        bool session_stopped = false;
        if (stoppable_session) {
          constexpr DWORD kPollIntervalMs = 100;
          while (true) {
            if (WaitForSingleObject(pi.hProcess, kPollIntervalMs) == WAIT_OBJECT_0) {
              break;  // application exited
            }
            if (UniController::IsSessionStopped()) {
              session_stopped = true;
              std::cerr << "[INFO] Stop profiling as the session is stopped" << std::endl;
              break;
            }
          }
          if (session_stopped) {
            if (WaitForSingleObject(pi.hProcess, kPollIntervalMs) == WAIT_OBJECT_0) {
              session_stopped = false;
            }
            else {
              // Session was stopped via --stop command
              // Stop profiling, wait for children to flush data, then compute metrics
              // Wait for all child processes to flush their metric data
              std::cerr << "[INFO] Wait for child process(es) to flush profile data" << std::endl;
              constexpr int kTimeoutSeconds = 5;
              const int max_iters = kTimeoutSeconds * 1000 / kPollIntervalMs;

              bool data_ready = false;
              int elapsed_ms = 0;
              for (int i = 0; i < max_iters; ++i) {
                // IsChildDataReadyTrusted() applies the start-of-flush grace: an early
                // ready result (the shared flush counters showing no flush in flight)
                // is not trusted until the grace elapses, so a child that has not yet
                // observed the stop and begun flushing is not skipped.
                if (UniController::IsChildDataReadyTrusted(elapsed_ms)) {
                  data_ready = true;
                  break;
                }

                if (WaitForSingleObject(pi.hProcess, kPollIntervalMs) == WAIT_OBJECT_0) {
                  session_stopped = false;
                  data_ready = true;
                  break;
                }
                elapsed_ms += kPollIntervalMs;
              }

              if (!data_ready) {
                std::cerr << "[WARNING] Timed out waiting for child process(es) to flush profile data after " << kTimeoutSeconds << "s. Metric profile data may be incomplete." << std::endl;
              }
            }
          }
        }
        else {
          WaitForSingleObject(pi.hProcess, INFINITE);
        }
        if (job != nullptr && !session_stopped) {
          // The application exited; wait for the children it left running to
          // finish and flush their metric data.
          constexpr DWORD kChildWaitMs = 30000;
          const ULONGLONG deadline = GetTickCount64() + kChildWaitMs;
          JOBOBJECT_BASIC_ACCOUNTING_INFORMATION acct = {};
          while (QueryInformationJobObject(job, JobObjectBasicAccountingInformation, &acct, sizeof(acct), nullptr) &&
                 acct.ActiveProcesses > 0) {
            if (GetTickCount64() >= deadline) {
              std::cerr << "[WARNING] Timed out waiting for child process(es) to exit. Metric data may be incomplete." << std::endl;
              keep_data_dir = true;  // the child still writes there; TearDown() leaves it
              break;
            }
            Sleep(100);
          }
        }
        DisableProfiling();
        if (metrics_query_enabled) {
          // compute metrics of the application and of every child it created
          std::vector<uint32_t> pids;
          pids.push_back(app_pid);
          std::error_code ec;
          for (const auto& entry : CXX_STD_FILESYSTEM_NAMESPACE::directory_iterator(CXX_STD_FILESYSTEM_NAMESPACE::path(data_dir), ec)) {
            uint32_t pid = 0;
            if (utils::childfollow::ParseMetricQueryFilePid(entry.path().filename().string(), pid) && pid != app_pid) {
              pids.push_back(pid);
            }
          }
          for (uint32_t pid : pids) {
            ZeMetricProfiler::ComputeMetricsQueried(pid);
          }
        }
        if (utils::GetEnv("VTUNE_LITE_CaptureAssembly") == "1") {
          DumpKernelAssembly(LoggerFactory::Create(app_pid), data_dir);
        }
        if (session_stopped) {
          // wait for the application to complete
          WaitForSingleObject(pi.hProcess, INFINITE);
        }
      } else {
        WaitForSingleObject(pi.hProcess, INFINITE);
      }
      success = TRUE;
    }
    while (0);

    if (track_children && success && !keep_data_dir) {
      // Children are not confirmed drained after --stop, or when the job could
      // not be created or assigned: keep the data directory they may still use.
      JOBOBJECT_BASIC_ACCOUNTING_INFORMATION left = {};
      if (job == nullptr ||
          !QueryInformationJobObject(job, JobObjectBasicAccountingInformation, &left, sizeof(left), nullptr) ||
          left.ActiveProcesses > 0) {
        std::cerr << "[WARNING] Child processes could not be confirmed to have exited." << std::endl;
        keep_data_dir = true;
      }
      // Every followed child leaves a marker; the job does not see breakaway
      // children or their descendants.
      std::error_code ec;
      for (const auto& entry : CXX_STD_FILESYSTEM_NAMESPACE::directory_iterator(CXX_STD_FILESYSTEM_NAMESPACE::path(data_dir), ec)) {
        uint32_t bpid = 0;
        if (!utils::childfollow::ParseChildMarkerPid(entry.path().filename().string(), bpid)) {
          continue;
        }
        HANDLE proc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, bpid);
        DWORD code = 0;
        // Only an invalid pid (no such process) or a confirmed exit counts as
        // drained; a denied or failed query leaves the directory in place.
        bool alive = true;
        if (proc != nullptr) {
          alive = !GetExitCodeProcess(proc, &code) || code == STILL_ACTIVE;
          CloseHandle(proc);
        } else if (GetLastError() == ERROR_INVALID_PARAMETER) {
          alive = false;
        }
        if (alive) {
          std::cerr << "[WARNING] Child process " << bpid << " may still be running." << std::endl;
          keep_data_dir = true;
        }
      }
    }

    if (job != nullptr) {
      CloseHandle(job);
    }

    if (!success) {
      // The target was created suspended and never resumed; do not leave it behind.
      TerminateProcess(pi.hProcess, 1);
      CloseHandle(pi.hThread);
      CloseHandle(pi.hProcess);
      std::cerr << "[ERROR] Failed to initialize the tool " << std::endl;
      TearDown();
      return 1;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
  }
  else {
    std::cerr << "[ERROR] Failed to launch target application: " << app_args[0] << std::endl;
    Usage(argv[0]);
    return 1;
  }
#endif /* _WIN32 */

  TearDown();

#ifdef _WIN32
  return 0;
#else /* _WIN32 */
  // The application's exit status where vtune-lite forked it in place of an exec (see
  // reported_child); 0 otherwise.
  return reported_exit_code;
#endif /* _WIN32 */
}
#endif /* VTUNE_LITE_FUZZ */
