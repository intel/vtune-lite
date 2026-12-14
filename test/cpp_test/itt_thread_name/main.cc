//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

// Names threads with __itt_thread_set_name and runs a short ITT task on each.
// check_thread_names.py runs it under vtune-lite and reads the row names back.
//   (none)  "main thread", "worker "one"", "named late", and one unnamed thread
//   rename  the main thread gets 3 names, between and after its 3 tasks
//   l0      a thread makes Level Zero calls before and after it names itself
//   detach  run with --start-paused: a name set after __itt_detach must not reach the closed trace

#include <ittnotify.h>
#include <level_zero/ze_api.h>

#include <chrono>
#include <cstdio>
#include <string>
#include <thread>

static __itt_domain* domain = nullptr;

static void Task(const char* name) {
  __itt_task_begin(domain, __itt_null, __itt_null, __itt_string_handle_create(name));
  std::this_thread::sleep_for(std::chrono::milliseconds(5));
  __itt_task_end(domain);
}

int main(int argc, char** argv) {
  std::string mode = argc > 1 ? argv[1] : "";
  domain = __itt_domain_create("test");

  if (mode == "rename") {
    Task("first_task");
    __itt_thread_set_name("renamed");
    Task("second_task");
    __itt_thread_set_name("renamed again");
    Task("third_task");
    __itt_thread_set_name("final name");  // after the last task
    return 0;
  }

  if (mode == "detach") {
    __itt_resume();  // collection starts paused
    __itt_thread_set_name("before detach");
    Task("detach_task");
    __itt_detach();  // writes and closes the trace right away
    __itt_thread_set_name("after detach");
    Task("ignored_task");
    return 0;
  }

  if (mode == "l0") {
    if (zeInit(ZE_INIT_FLAG_GPU_ONLY) != ZE_RESULT_SUCCESS) {
      std::fprintf(stderr, "zeInit failed\n");
      return 1;
    }
    std::thread worker([] {
      uint32_t count = 0;
      zeDriverGet(&count, nullptr);  // before the name, still shows under it
      __itt_thread_set_name("l0 worker");
      zeDriverGet(&count, nullptr);
    });
    worker.join();
    return 0;
  }

  __itt_thread_set_name("main thread");
  Task("main_task");

  // The quotes check that the JSON output escapes the name.
  std::thread named([] { __itt_thread_set_name("worker \"one\""); Task("named_task"); });
  std::thread unnamed([] { Task("unnamed_task"); });
  // Named after its task. The name is written at the call, the task when the thread exits.
  std::thread late([] { Task("late_task"); __itt_thread_set_name("named late"); });

  named.join();
  unnamed.join();
  late.join();
  return 0;
}
