# ==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================
#
# vtune-lite-owned header fetching.
#
# vtune-lite builds against pinned upstream headers (Level Zero, compute-runtime,
# IGA). Headers installed on the host are used when they are new enough;
# otherwise the pinned ones are fetched into the build tree. Each macro below
# creates its target once and makes the given target compile against the
# selected headers.
#
#   -DVTUNE_LITE_FETCH_THIRD_PARTY=OFF   never fetch (offline and distro builds);
#                                      configuration fails with a clear message
#                                      if a dependency is missing.
#   -DVTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR=<path>
#                                      compute-runtime source tree to take the
#                                      Level Zero driver extension headers from
#                                      (wins over installed headers and cloning).

# Pinned and minimum versions of every third-party dependency.
include("${CMAKE_CURRENT_LIST_DIR}/ThirdPartyVersions.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/FetchGit.cmake")

set(VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR "" CACHE PATH
  "compute-runtime source tree to take the Level Zero driver extension headers from, instead of installed ones or a clone")

# Set <out_var> to the include directory that provides <header> and declares
# <symbol>, or to "" if there is none. The symbol tells a new enough header from
# an older installed one.
function(VtuneLiteFindSystemHeader out_var header symbol)
  set(${out_var} "" PARENT_SCOPE)
  find_path(_inc_dir NAMES ${header} HINTS ENV CPATH NO_CACHE)
  if (_inc_dir)
    file(STRINGS "${_inc_dir}/${header}" _found REGEX "${symbol}" LIMIT_COUNT 1)
    if (_found)
      set(${out_var} "${_inc_dir}" PARENT_SCOPE)
    endif()
  endif()
endfunction()

# Installed Level Zero headers, if the installed loader is v1.32.0 or newer (the
# first release with the stable graph API, and the pin used for fetching).
# The version comes from pkg-config; the headers must also be complete.
# Evaluated once.
function(VtuneLiteFindSystemLevelZero out_var)
  get_property(_done GLOBAL PROPERTY VTUNE_LITE_SYSTEM_L0_DONE)
  if (NOT _done)
    set(_inc "")
    find_package(PkgConfig QUIET)
    if (PkgConfig_FOUND)
      pkg_check_modules(_UT_ZE QUIET IMPORTED_TARGET libze_loader)
      if (_UT_ZE_FOUND AND _UT_ZE_VERSION VERSION_GREATER_EQUAL VTUNE_LITE_MIN_LEVEL_ZERO_VERSION)
        pkg_get_variable(_inc libze_loader includedir)
        foreach(_header level_zero/ze_api.h level_zero/zes_api.h level_zero/zet_api.h
                        level_zero/zer_api.h level_zero/layers/zel_tracing_api.h
                        level_zero/layers/zel_tracing_register_cb.h)
          if (_inc AND NOT EXISTS "${_inc}/${_header}")
            set(_inc "")
          endif()
        endforeach()
      endif()
    endif()
    set_property(GLOBAL PROPERTY VTUNE_LITE_SYSTEM_L0_DONE TRUE)
    set_property(GLOBAL PROPERTY VTUNE_LITE_SYSTEM_L0_INC "${_inc}")
  endif()
  get_property(_inc GLOBAL PROPERTY VTUNE_LITE_SYSTEM_L0_INC)
  set(${out_var} "${_inc}" PARENT_SCOPE)
endfunction()

# Resolved at include time (CMAKE_CURRENT_LIST_DIR inside a macro would expand
# relative to the caller), so the macros work from any CMakeLists.txt.
set(VTUNE_LITE_COMPUTE_RUNTIME_VENDORED_INC "${CMAKE_CURRENT_LIST_DIR}/../third_party/compute-runtime/include")
if (NOT VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR AND DEFINED ENV{VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR})
  set(VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR "$ENV{VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR}")
endif()

# Make TARGET compile against IGA API headers: installed ones if new enough,
# otherwise the pinned ones fetched into the build tree.
#
#   VtuneLiteGetIGAHeaders(<target> <iga_commit>)
#
# <iga_commit> is the intel-graphics-compiler revision to fetch.
#
# Notes:
#   - Installed IGA headers are used only if they define IGA_XE3P_XPC, the newest
#     platform vtune-lite uses (first in intel-graphics-compiler v2.26.0), and
#     igc/igfxfmid.h defines IGFX_XE3P_CORE; if
#     pkg-config reports an igc-opencl version it must be at least that too.
#     Otherwise the pinned ones are fetched.
#   - Fetched headers are added with BEFORE so they win over any stale system
#     copy on the include search order.
#   - igc/igfxfmid.h (GFXCORE_FAMILY) comes from the same intel-graphics-compiler
#     revision, so the core families match the IGA architectures.
#   - Only the C API headers are needed at build time; the iga64 shared library
#     is loaded at runtime via LibraryLoader (dlopen/LoadLibrary).
macro(VtuneLiteGetIGAHeaders TARGET IGA_COMMIT)
  set(IGA_INC_PATH "${CMAKE_BINARY_DIR}")

  # Decide and create the target once; the macro may be called for several targets.
  if (NOT TARGET vtune_lite_iga_headers)
    VtuneLiteFindSystemHeader(VTUNE_LITE_SYSTEM_IGA_INC iga/iga.h "IGA_XE3P_XPC")
    find_package(PkgConfig QUIET)
    # kernel_disassembler.h also needs igc/igfxfmid.h with the newest core family.
    if (VTUNE_LITE_SYSTEM_IGA_INC)
      VtuneLiteFindSystemHeader(VTUNE_LITE_SYSTEM_IGFX_INC igc/igfxfmid.h "IGFX_XE3P_CORE")
      if (NOT VTUNE_LITE_SYSTEM_IGFX_INC)
        set(VTUNE_LITE_SYSTEM_IGA_INC "")
      endif()
    endif()
    if (VTUNE_LITE_SYSTEM_IGA_INC AND PkgConfig_FOUND)
      pkg_check_modules(_UT_IGC QUIET igc-opencl)
      if (_UT_IGC_FOUND AND _UT_IGC_VERSION VERSION_LESS VTUNE_LITE_MIN_IGC_VERSION)
        set(VTUNE_LITE_SYSTEM_IGA_INC "")
      endif()
    endif()
    if (VTUNE_LITE_SYSTEM_IGA_INC)
      message(STATUS "Using installed IGA headers from ${VTUNE_LITE_SYSTEM_IGA_INC}")
      # Staged copies from an earlier fetched-header build would shadow them.
      foreach(_stale iga/iga.h iga/iga_types_ext.hpp iga/iga_types_swsb.hpp
                     iga/iga_bxml_ops.hpp iga/iga_bxml_enums.hpp igc/igfxfmid.h)
        file(REMOVE "${CMAKE_BINARY_DIR}/${_stale}")
      endforeach()
      add_custom_target(vtune_lite_iga_headers ALL)
    elseif (NOT VTUNE_LITE_FETCH_THIRD_PARTY AND NOT EXISTS "${CMAKE_BINARY_DIR}/intel-graphics-compiler/.git")
      VtuneLiteFetchDisabled("IGA headers (intel-graphics-compiler v2.26.0 or newer)"
        "Install a recent intel-graphics-compiler development package, or use -DVTUNE_LITE_FETCH_THIRD_PARTY=ON.")
    else()
      VtuneLiteFetchGit(_iga_src intel-graphics-compiler
        https://github.com/intel/intel-graphics-compiler.git ${IGA_COMMIT} ${IGA_COMMIT})
      VtuneLiteCopyFiles("${_iga_src}/visa/iga/IGALibrary/api" "${IGA_INC_PATH}/iga"
        iga.h iga_types_ext.hpp iga_types_swsb.hpp iga_bxml_ops.hpp iga_bxml_enums.hpp)
      VtuneLiteCopyFiles("${_iga_src}/inc/common" "${IGA_INC_PATH}/igc" igfxfmid.h)
      add_custom_target(vtune_lite_iga_headers ALL)
    endif()
  endif()

  if (NOT VTUNE_LITE_SYSTEM_IGA_INC)
    target_include_directories(${TARGET}
      BEFORE PUBLIC "${IGA_INC_PATH}")
  else()
    target_include_directories(${TARGET} PUBLIC "${VTUNE_LITE_SYSTEM_IGA_INC}" "${VTUNE_LITE_SYSTEM_IGFX_INC}")
  endif()
  add_dependencies(${TARGET}
    vtune_lite_iga_headers)
endmacro()

# Fetch the pinned Level Zero API headers into the build tree and make TARGET
# compile against them.
#
#   VtuneLiteGetLevelZeroHeaders(<target> <level_zero_commit>)
#
# <level_zero_commit> is the oneapi-src/level-zero revision to fetch. The headers
# are the input of the tracing-callback generator, so the pin is deliberately
# explicit.
macro(VtuneLiteGetLevelZeroHeaders TARGET LEVEL_ZERO_COMMIT)
  VtuneLiteFindSystemLevelZero(VTUNE_LITE_SYSTEM_L0_INC_PATH)

  if (VTUNE_LITE_SYSTEM_L0_INC_PATH)
    set(L0_INC_PATH "${VTUNE_LITE_SYSTEM_L0_INC_PATH}")
    if (NOT TARGET vtune_lite_level_zero_headers)
      message(STATUS "Using installed Level Zero headers from ${L0_INC_PATH}")
      # Staged copies from an earlier fetched-header build would shadow them.
      foreach(_stale ze_api.h zes_api.h zet_api.h zer_api.h
                     layers/zel_tracing_api.h layers/zel_tracing_register_cb.h)
        file(REMOVE "${CMAKE_BINARY_DIR}/level_zero/${_stale}")
      endforeach()
      add_custom_target(vtune_lite_level_zero_headers ALL)
    endif()
  else()
    if (NOT VTUNE_LITE_FETCH_THIRD_PARTY AND NOT EXISTS "${CMAKE_BINARY_DIR}/level-zero/.git")
      VtuneLiteFetchDisabled("Level Zero headers (v1.32.0 or newer)"
        "Install a recent level-zero development package, or use -DVTUNE_LITE_FETCH_THIRD_PARTY=ON.")
    endif()
    set(L0_INC_PATH "${CMAKE_BINARY_DIR}")

    # Create the fetch target once; the macro may be called for several targets.
    if (NOT TARGET vtune_lite_level_zero_headers)
      VtuneLiteFetchGit(_l0_src level-zero https://github.com/oneapi-src/level-zero.git
        ${LEVEL_ZERO_COMMIT} ${LEVEL_ZERO_COMMIT})
      VtuneLiteCopyFiles("${_l0_src}/include" "${L0_INC_PATH}/level_zero"
        ze_api.h zes_api.h zet_api.h zer_api.h)
      VtuneLiteCopyFiles("${_l0_src}/include/layers" "${L0_INC_PATH}/level_zero/layers"
        zel_tracing_api.h zel_tracing_register_cb.h)
      add_custom_target(vtune_lite_level_zero_headers ALL)
    endif()

    # BEFORE ensures the fetched headers win over any older /usr/include/level_zero.
    target_include_directories(${TARGET}
      BEFORE PUBLIC "${L0_INC_PATH}")
  endif()
  if (VTUNE_LITE_SYSTEM_L0_INC_PATH)
    # Needed for installs outside the compiler's default paths; CMake drops
    # implicit dirs such as /usr/include itself.
    target_include_directories(${TARGET} PUBLIC "${L0_INC_PATH}")
  endif()
  add_dependencies(${TARGET}
    vtune_lite_level_zero_headers)
endmacro()

# Make TARGET compile against the compute-runtime (NEO) headers that the public
# Level Zero and OpenCL packages do not provide.
#
# Level Zero driver extensions (ze_intel_gpu.h, ze_stypes.h, ze_intel_results.h,
# zet_intel_gpu_metric.h, driver_experimental/zex_*.h): taken from the source
# tree given by VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR if set; else the installed
# ones when the driver's development package (libze-intel-gpu-dev on deb,
# intel-level-zero-gpu-devel on rpm) is on the include path, complete, and new
# enough (declares zetIntelMetricTypeIpBitsExp); else copied into the build tree
# from a clone of the revision COMPUTE_RUNTIME_COMMIT
# (cmake/ThirdPartyVersions.cmake).
#
# OpenCL tracing headers (CL/tracing_api.h, CL/tracing_types.h,
# CL/cl_ext_private.h): no package ships them, so the copies vendored under
# third_party/compute-runtime/include (taken from COMPUTE_RUNTIME_COMMIT) are
# always used; nothing is fetched for them.
#
#   VtuneLiteGetComputeRuntimeHeaders(<target>)
macro(VtuneLiteGetComputeRuntimeHeaders TARGET)
  set(COMPUTE_RUNTIME_INC_PATH "${CMAKE_BINARY_DIR}")

  # Resolve the Level Zero extension headers once; the macro may be called for
  # several targets.
  if (NOT TARGET vtune_lite_compute_runtime_headers)
    # ze_loader.h includes driver_experimental/zex_api.h, so a package without it
    # is incomplete.
    set(_cr_l0_headers ze_stypes.h ze_intel_gpu.h ze_intel_results.h zet_intel_gpu_metric.h
                       driver_experimental/zex_api.h driver_experimental/zex_graph.h)
    # The copies an earlier configure of this build tree staged. Removed when the
    # installed headers are used: ${CMAKE_BINARY_DIR} is an explicit include
    # directory and would shadow them. The OpenCL tracing headers are vendored
    # now, so their copies always go.
    file(GLOB _cr_stale "${COMPUTE_RUNTIME_INC_PATH}/CL/tracing_api.h"
      "${COMPUTE_RUNTIME_INC_PATH}/CL/tracing_types.h"
      "${COMPUTE_RUNTIME_INC_PATH}/CL/cl_ext_private.h")
    file(GLOB _cr_stale_l0 "${COMPUTE_RUNTIME_INC_PATH}/level_zero/ze_stypes.h"
      "${COMPUTE_RUNTIME_INC_PATH}/level_zero/ze_intel_gpu.h"
      "${COMPUTE_RUNTIME_INC_PATH}/level_zero/ze_intel_results.h"
      "${COMPUTE_RUNTIME_INC_PATH}/level_zero/zet_intel_gpu_metric.h"
      "${COMPUTE_RUNTIME_INC_PATH}/level_zero/driver_experimental/zex_*.h")
    if (_cr_stale)
      file(REMOVE ${_cr_stale})
    endif()

    # An explicit source tree wins over installed headers; otherwise installed
    # headers that declare zetIntelMetricTypeIpBitsExp and are complete win over
    # fetching.
    set(_cr_sys_inc "")
    if (NOT VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR)
      VtuneLiteFindSystemHeader(_cr_sys_inc level_zero/zet_intel_gpu_metric.h
        "zetIntelMetricTypeIpBitsExp")
      if (_cr_sys_inc)
        foreach(_header ${_cr_l0_headers})
          if (_cr_sys_inc AND NOT EXISTS "${_cr_sys_inc}/level_zero/${_header}")
            message(STATUS "Installed Level Zero driver extension headers in ${_cr_sys_inc} "
                           "are incomplete (no level_zero/${_header}); not using them")
            set(_cr_sys_inc "")
          endif()
        endforeach()
      endif()
    endif()
    if (_cr_sys_inc)
      message(STATUS "Using installed Level Zero driver extension headers from ${_cr_sys_inc}")
      if (_cr_stale_l0)
        file(REMOVE ${_cr_stale_l0})
      endif()
      set_property(GLOBAL PROPERTY VTUNE_LITE_CR_SYSTEM_INC "${_cr_sys_inc}")
    else()
      if (NOT VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR AND NOT VTUNE_LITE_FETCH_THIRD_PARTY
          AND NOT EXISTS "${CMAKE_BINARY_DIR}/compute-runtime/.git")
        VtuneLiteFetchDisabled("Level Zero driver extension headers (driver development package declaring zetIntelMetricTypeIpBitsExp, with ${_cr_l0_headers})"
          "Install a recent libze-intel-gpu-dev / intel-level-zero-gpu-devel, set -DVTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR=<compute-runtime source tree>, or use -DVTUNE_LITE_FETCH_THIRD_PARTY=ON.")
      endif()
      if (VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR)
        foreach(_header ${_cr_l0_headers})
          if (NOT EXISTS "${VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR}/level_zero/include/level_zero/${_header}")
            message(FATAL_ERROR
              "VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR=${VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR} is not a "
              "compute-runtime source tree: level_zero/include/level_zero/${_header} is missing.")
          endif()
        endforeach()
        set(_cr_src "${VTUNE_LITE_COMPUTE_RUNTIME_SRC_DIR}")
        message(STATUS "Using compute-runtime sources from ${_cr_src} (pinned revision is ${COMPUTE_RUNTIME_COMMIT})")
      else()
        VtuneLiteFetchGit(_cr_src compute-runtime https://github.com/intel/compute-runtime.git
          ${COMPUTE_RUNTIME_COMMIT} ${COMPUTE_RUNTIME_COMMIT})
      endif()
      set(_l0_include "${_cr_src}/level_zero/include/level_zero")
      VtuneLiteCopyFiles("${_l0_include}" "${COMPUTE_RUNTIME_INC_PATH}/level_zero"
        ze_stypes.h ze_intel_gpu.h ze_intel_results.h zet_intel_gpu_metric.h)
      file(GLOB _zex_headers RELATIVE "${_l0_include}/driver_experimental"
        "${_l0_include}/driver_experimental/zex_*.h")
      VtuneLiteCopyFiles("${_l0_include}/driver_experimental"
        "${COMPUTE_RUNTIME_INC_PATH}/level_zero/driver_experimental" zex_graph.h ${_zex_headers})
      set_property(GLOBAL PROPERTY VTUNE_LITE_CR_SYSTEM_INC "")
    endif()
    add_custom_target(vtune_lite_compute_runtime_headers ALL)
  endif()

  get_property(_cr_sys_inc GLOBAL PROPERTY VTUNE_LITE_CR_SYSTEM_INC)
  if (_cr_sys_inc)
    target_include_directories(${TARGET} PUBLIC "${_cr_sys_inc}")
  else()
    target_include_directories(${TARGET} PUBLIC "${COMPUTE_RUNTIME_INC_PATH}")
  endif()
  target_include_directories(${TARGET}
    PUBLIC "${VTUNE_LITE_COMPUTE_RUNTIME_VENDORED_INC}")
  add_dependencies(${TARGET}
    vtune_lite_compute_runtime_headers)
endmacro()

# Fetch ittapi at <commit>, copy the ITT headers into <build dir>/ittheaders and
# build libittnotify into <build dir>. With <install_path>, also install it there.
#
#   VtuneLiteBuildITT(<commit> [<install_path>])
function(VtuneLiteBuildITT commit)
  VtuneLiteFetchGit(_itt_src ittapi https://github.com/intel/ittapi.git ${commit} ${commit})
  set(_headers "${CMAKE_BINARY_DIR}/ittheaders")
  VtuneLiteCopyFiles("${_itt_src}/src/ittnotify" "${_headers}"
    disable_warnings.h ittnotify_config.h ittnotify_static.c ittnotify_static.h ittnotify_types.h)
  VtuneLiteCopyFiles("${_itt_src}/include" "${_headers}" ittnotify.h)
  VtuneLiteCopyFiles("${_itt_src}/include/legacy" "${_headers}/legacy" ittnotify.h)

  set(_build "${CMAKE_BINARY_DIR}/ittapi-build")
  execute_process(COMMAND "${CMAKE_COMMAND}" -S "${_itt_src}" -B "${_build}"
                          -G "${CMAKE_GENERATOR}" "-DCMAKE_MAKE_PROGRAM=${CMAKE_MAKE_PROGRAM}"
                          -DCMAKE_BUILD_TYPE=Release -Wno-dev
                          "-DCMAKE_ARCHIVE_OUTPUT_DIRECTORY_RELEASE=${_build}/bin"
                          "-DCMAKE_C_FLAGS=${VTUNE_LITE_HARDENING_C_FLAGS}"
                  RESULT_VARIABLE _rc)
  # --config selects Release for multi-config generators too.
  if (_rc EQUAL 0)
    execute_process(COMMAND "${CMAKE_COMMAND}" --build "${_build}" --config Release
                    RESULT_VARIABLE _rc)
  endif()
  if (_rc EQUAL 0 AND ARGV1)
    execute_process(COMMAND "${CMAKE_COMMAND}" --install "${_build}" --config Release
                            --prefix "${ARGV1}"
                    RESULT_VARIABLE _rc)
  endif()
  if (NOT _rc EQUAL 0)
    message(FATAL_ERROR "Error occurred while building ITT component")
  endif()
  if (WIN32)
    set(_lib libittnotify.lib)
  else()
    set(_lib libittnotify.a)
  endif()
  file(COPY_FILE "${_build}/bin/${_lib}" "${CMAKE_BINARY_DIR}/${_lib}" ONLY_IF_DIFFERENT)
endfunction()
