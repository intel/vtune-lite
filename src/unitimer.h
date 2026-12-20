//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

#ifndef VTUNE_LITE_UNITIMER_H
#define VTUNE_LITE_UNITIMER_H

#include "utils/utils.h"
#include <chrono>
#include <iostream>
#include <string>

class UniTimer {
public:
    static void StartUniTimer(void) {
#if defined(_WIN32)
        if (frequency_.QuadPart == 0) {
          if (!QueryPerformanceFrequency(&frequency_)) {
            std::cerr << "[ERROR] Failed to query performance counter frequency" << std::endl;
            exit(-1);
          }
        }
#endif /* _WIN32 */
        uint64_t smallest_delta = uint64_t(-1);
        if ((utils::GetEnv("VTUNE_LITE_SystemTime") != "1") && (epoch_start_time_ == 0)) {
            // loop multiple times to mitigate context switch impact
            for (int i = 0; i < 200; i++) {
                const std::chrono::time_point<std::chrono::system_clock> t0 = std::chrono::system_clock::now();
                uint64_t t1 = GetHostTimestamp();
                uint64_t t2 = GetHostTimestamp();
                const std::chrono::time_point<std::chrono::system_clock> t3 = std::chrono::system_clock::now();
                uint64_t delta = std::chrono::duration_cast<std::chrono::nanoseconds>(t3.time_since_epoch()).count() - std::chrono::duration_cast<std::chrono::nanoseconds>(t0.time_since_epoch()).count();
                if (delta < smallest_delta) {
                    // Calibrate the epoch offset using the same host clock
                    // as GetHostTimestamp and the trace records.
                    epoch_start_time_ = std::chrono::duration_cast<std::chrono::nanoseconds>(t0.time_since_epoch()).count() + (t2 - t1) - t1;
                    smallest_delta = delta;
                }
            }
        }
        smallest_delta = uint64_t(-1);
        for (int i = 0; i < 200; i++) {
            uint64_t t0 = GetHostTimestamp();
            uint64_t t1 = GetHostBootTimestamp();
            uint64_t t2 = GetHostBootTimestamp();
            uint64_t t3 = GetHostTimestamp();
            uint64_t delta = t3 - t0;
            if (delta < smallest_delta) {
                boot_monotonic_raw_time_diff_  = t0 + (t2 - t1) - t1;
                smallest_delta = delta;
            }
        }
        smallest_delta = uint64_t(-1);
        for (int i = 0; i < 200; i++) {
            uint64_t t0 = GetHostTimestamp();
            uint64_t t1 = GetHostTaiTimestamp();
            uint64_t t2 = GetHostTaiTimestamp();
            uint64_t t3 = GetHostTimestamp();
            uint64_t delta = t3 - t0;
            if (delta < smallest_delta) {
                tai_monotonic_raw_time_diff_  = t0 + (t2 - t1) - t1;
                smallest_delta = delta;
            }
        }
        InitTraceTsBase();
    }

    // Pin the trace ts base to the current wall clock, aligned down; later calls keep it.
    static void InitTraceTsBase() {
        if (trace_ts_base_ns_ == 0) {
            trace_ts_base_ns_ = ((epoch_start_time_ + GetHostTimestamp()) / kTraceTsBaseAlignNs) * kTraceTsBaseAlignNs;
        }
    }

    static uint64_t GetEpochTime(uint64_t systime) {
        return epoch_start_time_ + systime;
    }

    // Trace "ts" in microseconds, relative to a fixed epoch-aligned base instead of the Unix epoch.
    // An absolute epoch in us is ~1.8e15, where a double has only 0.25 us resolution: sub-us parts
    // were quantized, and Perfetto's us->ns conversion (~1.8e18 ns, above 2^53) then rounded to 256 ns,
    // making back-to-back slices on one track overlap (SLICE_SPILL_OVERLAPPING_COMPLETE_EVENT).
    // The base is taken from the wall clock when the timer starts, so ts is at most ~30 days plus the
    // trace length however long the host has been up (epoch_start_time_ alone would keep the uptime
    // in ts). It is a multiple of kTraceTsBaseAlignNs so processes of one run share it and stay
    // aligned when merged. An event older than the base (recorded before the timer started) gets a
    // negative ts.
    static double GetEpochTimeInUs(uint64_t systime) {
        int64_t t = int64_t(epoch_start_time_ + systime) - int64_t(TraceTsBaseNs());
        bool neg = t < 0;
        uint64_t m = neg ? uint64_t(-t) : uint64_t(t);
        uint64_t us = m / 1000;
        uint64_t ns = m % 1000;
        double v = double(us) + (double(ns) * 0.001);
        return neg ? -v : v;
    }

    // The metadata event every Chrome JSON trace carries so absolute time can be recovered:
    // wall-clock ns = base_ns + ts_us * 1000. vtune-lite-mergetrace reads it to realign files
    // whose bases differ (e.g. ranks started on opposite sides of a base boundary).
    static std::string TraceTsBaseMetadataJson(uint64_t pid) {
        return std::string("{\"ph\": \"M\", \"name\": \"") + kTraceTsBaseEventName + "\", \"pid\": " +
               std::to_string(pid) + ", \"args\": {\"base_ns\": " + std::to_string(TraceTsBaseNs()) + "}}";
    }

    // Base subtracted from every trace "ts", in ns since the Unix epoch.
    // Fixed once per process (see InitTraceTsBase), 0 until the timer has started.
    static uint64_t TraceTsBaseNs() {
        return trace_ts_base_ns_;
    }

    static double GetTimeInUs(uint64_t systime) {
        // (double(1.0) * systime / 1000.0);
        uint64_t us = systime / 1000;
        uint64_t ns = systime % 1000;
        return double(us) + (double(ns) * 0.001);
    }

    static uint64_t GetHostTimestampFromBootTimestamp(uint64_t ts) {
        return ts + boot_monotonic_raw_time_diff_;
    }

    static uint64_t GetHostTimestampFromTaiTimestamp(uint64_t ts) {
        return ts + tai_monotonic_raw_time_diff_;
    }

    static uint64_t GetHostTaiTimestamp() {
#if defined(_WIN32)
        LARGE_INTEGER ticks;
        if (!QueryPerformanceCounter(&ticks)) {
          std::cerr << "[ERROR] Failed to query performance counter" << std::endl;
          exit(-1);
        }
        return ticks.QuadPart * (NSEC_IN_SEC / frequency_.QuadPart);
#else /* _WIN32 */
        timespec ts;
        if (clock_gettime(CLOCK_TAI, &ts)) {
          std::cerr << "[ERROR] Failed to get timestamp" << std::endl;
          exit(-1);
        }
        return ts.tv_sec * NSEC_IN_SEC + ts.tv_nsec;
#endif /* _WIN32 */
    }

    static uint64_t GetHostBootTimestamp() {
#if defined(_WIN32)
        LARGE_INTEGER ticks;
        if (!QueryPerformanceCounter(&ticks)) {
          std::cerr << "[ERROR] Failed to query performance counter" << std::endl;
          exit(-1);
        }
        return ticks.QuadPart * (NSEC_IN_SEC / frequency_.QuadPart);
#else /* _WIN32 */
        timespec ts;
        if (clock_gettime(CLOCK_BOOTTIME, &ts)) {
          std::cerr << "[ERROR] Failed to get timestamp" << std::endl;
          exit(-1);
        }
        return ts.tv_sec * NSEC_IN_SEC + ts.tv_nsec;
#endif /* _WIN32 */
    }

    static uint64_t GetHostTimestamp() {
#if defined(_WIN32)
        LARGE_INTEGER ticks;
        if (!QueryPerformanceCounter(&ticks)) {
          std::cerr << "[ERROR] Failed to query performance counter" << std::endl;
          exit(-1);
        }
        return ticks.QuadPart * (NSEC_IN_SEC / frequency_.QuadPart);
#else /* _WIN32 */
        timespec ts;
        if (clock_gettime(CLOCK_MONOTONIC_RAW, &ts)) {
          std::cerr << "[ERROR] Failed to get timestamp" << std::endl;
          exit(-1);
        }
        return ts.tv_sec * NSEC_IN_SEC + ts.tv_nsec;
#endif /* _WIN32 */
    }
private:
    static constexpr const char* kTraceTsBaseEventName = "trace_ts_base_ns";
    static constexpr uint64_t kTraceTsBaseAlignNs = 30ULL * 24 * 3600 * 1000000000ULL;  // 30 days
    inline static uint64_t epoch_start_time_ = 0;
    inline static uint64_t trace_ts_base_ns_ = 0;
    inline static int64_t boot_monotonic_raw_time_diff_ = 0;
    inline static int64_t tai_monotonic_raw_time_diff_ = 0;
#if defined(_WIN32)
    inline static LARGE_INTEGER frequency_{{0}};
#endif /* _WIN32 */
};

#endif // VTUNE_LITE_UNITIMER_H
