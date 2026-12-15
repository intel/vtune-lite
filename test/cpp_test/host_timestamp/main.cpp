//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

#include <chrono>
#include <cmath>
#include <string>
#include <thread>
#include <iostream>
#include "unitimer.h"

#define FIRST_THRESHOLD 100  // 100 ns
#define SECOND_THRESHOLD 10000 // 10 us

int main(int argc, char *argv[]) {
    int ret = 0;

    UniTimer::StartUniTimer();

    uint64_t s0 = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::system_clock::now().time_since_epoch()).count();
    uint64_t timestamp_ns = UniTimer::GetEpochTime(UniTimer::GetHostTimestamp());
    uint64_t s1 = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::system_clock::now().time_since_epoch()).count();
    uint64_t system_time_ns = (s0 + s1) / 2;
    int64_t diff_ns = (timestamp_ns > system_time_ns) ? (timestamp_ns - system_time_ns) : -1 * (system_time_ns - timestamp_ns);

    if (diff_ns > FIRST_THRESHOLD || diff_ns < -1 * FIRST_THRESHOLD) {
        std::cout << "ERROR: UniTimer is ahead of system clock by " << diff_ns << " ns" << std::endl;
        ret = -1;
    }
    else {
        std::cout << "INFO: UniTimer is ahead of system clock by " << diff_ns << " ns (within threshold of +/-" << FIRST_THRESHOLD << ")" << std::endl;
    }

    std::this_thread::sleep_for(std::chrono::milliseconds(2000));

    s0 = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::system_clock::now().time_since_epoch()).count();
    uint64_t timestamp_ns1 = UniTimer::GetEpochTime(UniTimer::GetHostTimestamp());
    s1 = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::system_clock::now().time_since_epoch()).count();
    uint64_t system_time_ns1 = (s0 + s1) / 2;
    int64_t diff_ns1 = (timestamp_ns1 > system_time_ns1) ? (timestamp_ns1 - system_time_ns1) : -1 * (system_time_ns1 - timestamp_ns1);

    if (diff_ns1 > SECOND_THRESHOLD || diff_ns1 < -1 * SECOND_THRESHOLD) {
        double dt = (system_time_ns1 - system_time_ns) / 1000000000.0;
        std::cout << "WARNING: After " << dt << " seconds, UniTimer is ahead of system clock by " << diff_ns1 << " ns" << std::endl;
        std::cout << "WARNING: drift vs system clock = " << (double)diff_ns1 / dt <<  " ns/sec" << std::endl;
    }

    // UNITRACEI-332: trace "ts" (us) must keep sub-us precision. A double of an absolute epoch
    // in us cannot (0.25 us at 1.8e15), so it is relative to a base. Check that ts*1000 is an
    // exact ns count and that nearby instants stay distinguishable.
    uint64_t base_ns = UniTimer::TraceTsBaseNs();
    for (uint64_t off : {0ULL, 1ULL, 63ULL, 250ULL, 999ULL, 123456789ULL}) {
        uint64_t sys = UniTimer::GetHostTimestamp() + off;
        uint64_t abs_ns = UniTimer::GetEpochTime(sys);
        double ts_us = UniTimer::GetEpochTimeInUs(sys);
        double expect_ns = double(int64_t(abs_ns) - int64_t(base_ns));
        double got_ns = ts_us * 1000.0;
        if (ts_us > 1e13 || got_ns - expect_ns > 0.5 || expect_ns - got_ns > 0.5) {
            std::cout << "ERROR: ts " << ts_us << " us is not ns-exact (expected " << expect_ns << " ns, got " << got_ns << ")" << std::endl;
            ret = -1;
        }
    }
    // The base is pinned to the wall clock at start, so ts stays small however long the host was up
    // (<= 30 days of base slack), and an event older than the base gets a negative ts.
    {
        double now_us = UniTimer::GetEpochTimeInUs(UniTimer::GetHostTimestamp());
        if (now_us < 0 || now_us > 31.0 * 24 * 3600 * 1e6) {
            std::cout << "ERROR: ts " << now_us << " us is not within one base period of the base" << std::endl;
            ret = -1;
        }
        double before = UniTimer::GetEpochTimeInUs(UniTimer::GetHostTimestamp() - 40ULL * 24 * 3600 * 1000000000ULL);
        if (before >= 0) {
            std::cout << "ERROR: event older than the base should have a negative ts, got " << before << std::endl;
            ret = -1;
        }
    }
    // The ticket case: a 2.187 us barrier, then a slice 2.250 us later (63 ns gap) must not overlap.
    {
        uint64_t sys = UniTimer::GetHostTimestamp();
        double b_end = UniTimer::GetEpochTimeInUs(sys) + UniTimer::GetTimeInUs(2187);
        double m_ts = UniTimer::GetEpochTimeInUs(sys + 2250);
        if (b_end > m_ts) {
            std::cout << "ERROR: adjacent slices overlap by " << (b_end - m_ts) * 1000 << " ns" << std::endl;
            ret = -1;
        }
    }

    // The base metadata event: valid JSON-ish shape, base equals TraceTsBaseNs(), and absolute
    // time is recoverable as base_ns + ts_us * 1000.
    {
        std::string meta = UniTimer::TraceTsBaseMetadataJson(42);
        std::string want = "\"base_ns\": " + std::to_string(base_ns) + "}";
        if (meta.find("\"name\": \"trace_ts_base_ns\"") == std::string::npos || meta.find("\"ph\": \"M\"") == std::string::npos ||
            meta.find("\"pid\": 42") == std::string::npos || meta.find(want) == std::string::npos) {
            std::cout << "ERROR: bad trace_ts_base_ns metadata: " << meta << std::endl;
            ret = -1;
        }
        uint64_t sys = UniTimer::GetHostTimestamp();
        double recovered_ns = double(base_ns) + UniTimer::GetEpochTimeInUs(sys) * 1000.0;
        if (std::abs(recovered_ns - double(UniTimer::GetEpochTime(sys))) > 512.0 /* double(1.8e18) ulp */) {
            std::cout << "ERROR: base_ns + ts does not recover the wall clock" << std::endl;
            ret = -1;
        }
    }

    return ret;
}
