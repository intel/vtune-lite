//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

#include <chrono>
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

    return ret;
}
