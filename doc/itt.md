# ITT API Support in Intel® VTune™ Lite

Intel® VTune™ Lite records a small part of the Intel® Instrumentation and Tracing
Technology (ITT) API and shows it in the timeline next to the Level Zero, OpenCL
and GPU rows. This page states what vtune-lite does with each ITT call. It is not a
reference for the API itself. For that, see the
[ITT/JIT APIs documentation](https://intel.github.io/ittapi) and the headers in
the [intel/ittapi](https://github.com/intel/ittapi) repository.

## How It Works

- vtune-lite must be built with **BUILD_WITH_ITT** on, which is the default.
  The build fetches intel/ittapi and builds its static `ittnotify` library
  (`libittnotify.a`, `libittnotify.lib` on Windows) into the build tree.
- When `vtune-lite` starts your program it sets **INTEL_LIBITTNOTIFY64** to its
  own collector library. The first ITT call loads the collector, and from then
  on every ITT call goes to vtune-lite.

Nothing is recorded unless one of these options is given:

| vtune-lite option                                              | What is recorded                                                               |
| -------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| **--chrome-itt-logging**                                 | Tasks, markers and events.                                                     |
| **--chrome-ccl-logging**, **--chrome-dnn-logging** | The same. These options turn on **--chrome-itt-logging** too.            |
| **--chrome-mpi-logging**                                 | The same, plus Intel® MPI communication, see the last row of the table below. |
| **--ccl-summary-report**, **-r**                   | The same, plus a summary of the time spent in `oneCCL::` tasks and events.   |
| none of these                                                  | Nothing. Pause, resume and detach still work.                                  |

```sh
vtune-lite --chrome-itt-logging ./myapp
vtune-lite-view -t myapp.<pid>.pftrace
```

## What vtune-lite Records

| ITT call                                                                            | What you get                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| ----------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `__itt_domain_create(name)`                                                       | A domain. Its name prefixes every task and marker in it.                                                                                                                                                                                                                                                                                                                                                                                                              |
| `__itt_string_handle_create(name)`                                                | A task or marker name, or a metadata key.                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `__itt_task_begin(domain, id, parent, name)` and `__itt_task_end(domain)`       | A slice named `domain::name` on the calling thread, from begin to end. Tasks nest on a thread. The `id` and `parent` arguments are ignored.                                                                                                                                                                                                                                                                                                                     |
| `__itt_metadata_add(domain, id, key, type, count, data)`                          | Arguments on the innermost open task of the calling thread, shown as `key: [values]`. Types `u64`, `s64`, `u32`, `s32`, `u16`, `s16` and `float` are supported. Values of type `double` are dropped.                                                                                                                                                                                                                                                |
| `__itt_metadata_str_add(domain, id, key, text, length)`                           | A text argument on the innermost open task. `length` must be the text length, not 0.                                                                                                                                                                                                                                                                                                                                                                                |
| `__itt_marker(domain, id, name, scope)`                                           | An instant event named `domain::name`. When `id` is not `__itt_null` its three parts are appended, for example `domain::name::7::0::0`.                                                                                                                                                                                                                                                                                                                       |
| `__itt_event_create(name, len)`, `__itt_event_start(e)`, `__itt_event_end(e)` | A slice named `name`, without a domain.                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `__itt_thread_set_name(name)`                                                    | Names the calling thread's row, which otherwise reads `Thread <tid>`. The last name set wins. Works with any **--chrome-** option that records host events, not only the ITT ones. |
| `__itt_pause()`, `__itt_resume()`                                               | Pause and resume collection of everything, not only ITT. Takes effect only with **--start-paused**. See [In-Application Control](../README.md#spatial-or-in-application-control-linux-and-windows).                                                                                                                                                                                                                                                              |
| `__itt_detach()`                                                                  | Stops collection for the rest of the run. There is no way back. With **--start-paused** or **--session** the trace is written right away, otherwise when the program exits.                                                                                                                                                                                                                                                                               |
| `__itt_task_end_internal_ex_info()`, `__itt_task_end_internal_callback_info()`  | Only with **--chrome-mpi-logging**. Intel® MPI ends its communication tasks with these two calls, which are not in the public ITT headers. Each becomes a slice with the message details as arguments: `ssize`, `src` and `stag` for the source, `dsize`, `dst` and `dtag` for the destination, and `mpi_counter` for communication started by a GPU kernel. See [Extended Support for Intel® MPI](../README.md#extended-support-for-intel-mpi). |

Every other ITT call is accepted and ignored: counters, frames, regions,
relations, tracks, histograms, heap and sync events, the Advisor model calls,
the `_ex` variants with a clock domain and overlapped tasks. The program keeps
running, nothing shows in the trace.

## Rules

- **Begin and end on the same thread.** A task end is matched with the innermost
  open task of the calling thread. The match is by domain. An end in another
  domain is dropped and the task stays open.
- **Metadata goes inside the task.** Add it after `__itt_task_begin` and before
  the matching `__itt_task_end`. Metadata added while no task is open is dropped.
- **The CCL summary only counts oneCCL.** **--ccl-summary-report** sums tasks
  and events whose name starts with `oneCCL::`. Other tasks and events are not
  in it.
- **Timestamps are host time**, so ITT slices line up with the API calls and
  the GPU rows of the same trace.
- **Linux and Windows** both work. On Windows the collector DLL exports its ITT
  entry points, so pause, resume and detach take effect there too.
- **Windows programs must use the `char` calls.** vtune-lite implements only
  the narrow-character forms of the calls that take a name. A program built with
  `UNICODE` calls the wide-character forms instead, so its tasks, markers,
  events, metadata and thread names are not recorded.
