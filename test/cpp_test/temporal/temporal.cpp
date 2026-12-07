//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

#include <sycl/sycl.hpp>
#include <iostream>
#ifdef _WIN32
#include <windows.h>
#else /* _WIN32 */
#include <unistd.h>
#endif /* _WIN32 */

using namespace sycl;
int main(int argc, char *argv[]) {
    std::string session;
    std::string vtune_lite_path;
    auto session_env = std::getenv("VTUNE_LITE_Session");
    if (session_env != nullptr) {
        session = session_env;
    }
#ifndef _WIN32
    // The launcher is found from the preloaded collector library: next to it in the
    // build tree, in ../bin when the library is in <prefix>/lib, or in ../../bin when
    // it is in a multiarch libdir such as <prefix>/lib/x86_64-linux-gnu.
    auto preload_env = std::getenv("LD_PRELOAD");
    if (preload_env != nullptr) {
        std::string lib_path = preload_env;
        auto pos = lib_path.find("libvtune_lite_tool");
        if (pos != std::string::npos) {
            unsetenv("LD_PRELOAD");
            auto dir_end = lib_path.find_last_of('/');
            std::string lib_dir = dir_end == std::string::npos ? "." : lib_path.substr(0, dir_end);
            for (const auto& candidate : {lib_dir + "/vtune-lite", lib_dir + "/../bin/vtune-lite",
                                          lib_dir + "/../../bin/vtune-lite"}) {
                if (::access(candidate.c_str(), X_OK) == 0) {  // not sycl::access
                    vtune_lite_path = candidate;
                    break;
                }
            }
            if (vtune_lite_path.empty()) {
                std::cerr << "[ERROR] vtune-lite executable not found next to or in ../bin or "
                             "../../bin of "
                          << lib_path << std::endl;
            }
        }
    }
#else /* _WIN32 */
    HMODULE hModule = GetModuleHandleW(L"vtune_lite_tool.dll");
    if (hModule != nullptr) {
        wchar_t module_path[MAX_PATH];
        if (GetModuleFileNameW(hModule, module_path, MAX_PATH) > 0) {
            std::wstring wide_path(module_path);
            std::string path(wide_path.begin(), wide_path.end());
            auto pos = path.find_last_of("\\/");
            if (pos != std::string::npos) {
                vtune_lite_path = path.substr(0, pos + 1) + "vtune-lite.exe";
            }
        }
    }
#endif /* _WIN32 */
    int GLOBAL_SIZE = 64 * 512;
    queue q{gpu_selector(), {property::queue::in_order()}};
    float *a = (float *)malloc_shared(sizeof(float)*GLOBAL_SIZE,q);
    float *b = (float *)malloc_shared(sizeof(float)*GLOBAL_SIZE,q);
    float *c = (float *)malloc_shared(sizeof(float)*GLOBAL_SIZE,q);
    for(int i = 0; i < GLOBAL_SIZE; i++) {
        a[i] = i;
        b[i] = i;
        c[i] = 0;
    }
    int WORKGROUP_SIZE = 64;
    q.parallel_for(nd_range<1>(GLOBAL_SIZE,WORKGROUP_SIZE),[=](auto i) {
        int index = i.get_local_id();
        c[0] = index;
    }).wait();

    q.parallel_for(nd_range<1>(GLOBAL_SIZE,WORKGROUP_SIZE),[=](auto i) {
        int index = i.get_group_linear_id();
        c[0] = index;
    }).wait();

    q.parallel_for(nd_range<1>(GLOBAL_SIZE,WORKGROUP_SIZE),[=](auto i) {
        int index = i.get_global_id();
        c[index] = a[index] + b[index];
    }).wait();

    if (!vtune_lite_path.empty() && !session.empty()) {
        auto command = vtune_lite_path + " --resume " + session;
        if (system(command.c_str()) != 0) {
            std::cerr << "[ERROR] Failed to resume session " << session << std::endl;
        }
    }

    WORKGROUP_SIZE = WORKGROUP_SIZE * 2;
    q.parallel_for(nd_range<1>(GLOBAL_SIZE,WORKGROUP_SIZE),[=](auto i) {
        int index = i.get_global_id();
        float f[128];
        
        float x = a[index];
        float y = b[index];

        for (int k = 0; k < 20; k++) {
            for (int i = 0; i < 64; i++) {
                f[i] = x + y + i;
            }

            for (int i = 0; i < 8; i++) {
                for (int j = 0; j < 64; j++) {
                    x  = x * f[j];
                    y  = y * f[j];
                }
            }
            c[index] = x + y;
        }
    }).wait();

    if (!vtune_lite_path.empty() && !session.empty()) {
        auto command = vtune_lite_path + " --pause " + session;
        if (system(command.c_str()) != 0) {
            std::cerr << "[ERROR] Failed to pause session " << session << std::endl;
		}
    }

    q.wait();

    free((void *)a, q);
    free((void *)b, q);
    free((void *)c, q);

    if (!vtune_lite_path.empty() && !session.empty()) {
        auto command = vtune_lite_path + " --stop " + session;
        if (system(command.c_str()) != 0) {
            std::cerr << "[ERROR] Failed to stop session " << session << std::endl;
        }
    }

    return 0;
}
