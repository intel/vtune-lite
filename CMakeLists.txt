cmake_minimum_required(VERSION 3.22)

# Need to check the build type first as project() can have default build type set,
# which can be different for different platforms.
if(NOT DEFINED CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE "Release")
endif()

project(vtune_lite C CXX)
find_package(Python 3.10 COMPONENTS Interpreter REQUIRED)

list(APPEND CMAKE_MODULE_PATH ${PROJECT_SOURCE_DIR}/cmake)
include(HeaderFetch)   # also loads cmake/ThirdPartyVersions.cmake
include(Hardening)

# Print the configured build type and target bitness. vtune-lite only supports
# 64-bit builds, so a 32-bit toolchain fails the configure step.
message(STATUS "Build Type: ${CMAKE_BUILD_TYPE}")
if(CMAKE_SIZEOF_VOID_P EQUAL 8)
  message(STATUS "Bitness: 64 bits")
else()
  message(FATAL_ERROR "32-bit mode is not supported")
endif()

set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

if(WIN32)
  #Win_Todo :  Default MPI is disabled on windows.It will be enabled once verified.
  option(BUILD_WITH_MPI
  "Build with support for MPI tracing"
  OFF
  )
else()
  option(BUILD_WITH_MPI
    "Build with support for MPI tracing"
    ON
  )
endif()

# These flags are forwarded to the compiler as macros, so they must be 0 or 1.
# 1/ON/TRUE/YES and 0/OFF/FALSE/NO are accepted (case-insensitive).
macro(normalize_build_flag flag default_value)
  if (NOT DEFINED ${flag})
    set(${flag} ${default_value})
  else()
    string(TOUPPER "${${flag}}" _flag_value)
    if (_flag_value MATCHES "^(1|ON|TRUE|YES)$")
      set(${flag} 1)
    elseif (_flag_value MATCHES "^(0|OFF|FALSE|NO)$")
      set(${flag} 0)
    else()
      message(FATAL_ERROR "${flag}=${${flag}} is invalid. Use 1/ON or 0/OFF.")
    endif()
  endif()
endmacro()

normalize_build_flag(BUILD_WITH_L0 1)
normalize_build_flag(BUILD_WITH_ITT 1)
normalize_build_flag(BUILD_WITH_XPTI 1)
normalize_build_flag(BUILD_WITH_OPENCL 1)
normalize_build_flag(BUILD_WITH_OMP 1) # OpenMP tracing

if (BUILD_WITH_MPI AND BUILD_WITH_ITT STREQUAL "0")
  message(FATAL_ERROR "BUILD_WITH_ITT=0 and BUILD_WITH_MPI=1 is not a valid configuration for vtune-lite tool.")
endif()

include(GNUInstallDirs)

add_compile_definitions(BUILD_WITH_ITT=${BUILD_WITH_ITT})
add_compile_definitions(BUILD_WITH_XPTI=${BUILD_WITH_XPTI})
add_compile_definitions(BUILD_WITH_OPENCL=${BUILD_WITH_OPENCL})
add_compile_definitions(BUILD_WITH_L0=${BUILD_WITH_L0})
add_compile_definitions(BUILD_WITH_OMP=${BUILD_WITH_OMP})

if(WIN32)
  set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} /std:c++17 /bigobj ")
  # Keep <windows.h> from defining min/max macros that break std::min/max.
  add_compile_definitions(NOMINMAX)
else()
  set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -std=c++17 -fvisibility=default")
endif()

# Tool Library
macro(FindHeadersPath TARGET L0_GEN_SCRIPT GEN_FILE_NAME custom_target)
  find_path(L0_INC_PATH
    NAMES level_zero
    PATHS ENV CPATH)
  if (NOT L0_INC_PATH)
    message(FATAL_ERROR
      "Level Zero headers path is not found.\n"
      "You may need to install oneAPI Level Zero Driver to fix this issue.")
  else()
    message(STATUS "Level Zero headers are found at ${L0_INC_PATH}")
  endif()

  set(L0_GEN_INC_PATH "${CMAKE_BINARY_DIR}")
  # The OpenCL tracing headers are vendored; the Level Zero driver extension
  # headers are the installed ones or the copies VtuneLiteGetComputeRuntimeHeaders
  # staged in the build tree.
  set(OCL_DIR_PATH "${VTUNE_LITE_COMPUTE_RUNTIME_VENDORED_INC}/CL")
  get_property(_ext_l0_inc GLOBAL PROPERTY VTUNE_LITE_CR_SYSTEM_INC)
  if (NOT _ext_l0_inc)
    set(_ext_l0_inc "${CMAKE_BINARY_DIR}")
  endif()
  # Regenerate when the parsed headers change (vendored OpenCL tracing headers,
  # installed or staged extension headers, loader headers); the staged copies
  # do not exist yet at the first configure, so only existing files are listed.
  file(GLOB _gen_inputs "${OCL_DIR_PATH}/*.h" "${_ext_l0_inc}/level_zero/*.h"
       "${_ext_l0_inc}/level_zero/driver_experimental/zex_*.h"
       "${L0_INC_PATH}/level_zero/*.h" "${L0_INC_PATH}/level_zero/layers/*.h")
  add_custom_target(${custom_target} ALL
                    DEPENDS ${L0_GEN_INC_PATH}/${GEN_FILE_NAME})
  add_custom_command(OUTPUT ${L0_GEN_INC_PATH}/${GEN_FILE_NAME}
                     COMMAND "${Python_EXECUTABLE}" ${L0_GEN_SCRIPT} ${L0_GEN_INC_PATH} "${L0_INC_PATH}/level_zero" "${OCL_DIR_PATH}" "${_ext_l0_inc}/level_zero"
                     DEPENDS ${L0_GEN_SCRIPT} "${PROJECT_SOURCE_DIR}/scripts/parse_l0_headers.py" ${_gen_inputs}
                     VERBATIM)
  target_include_directories(${TARGET}
    PUBLIC "${L0_GEN_INC_PATH}")
  add_dependencies(${TARGET}
    ${custom_target})
  # created by VtuneLiteGetLevelZeroHeaders and VtuneLiteGetComputeRuntimeHeaders;
  # the generators read the extension headers the latter stages
  add_dependencies(${custom_target} vtune_lite_level_zero_headers vtune_lite_compute_runtime_headers)
endmacro()

# Get Git Commit Hash
set(VTUNE_LITE_COMMIT_HASH "" CACHE STRING "Commit hash to embed instead of querying git (e.g. for source-archive builds)")
if(NOT "${VTUNE_LITE_COMMIT_HASH}" STREQUAL "" AND
   NOT "${VTUNE_LITE_COMMIT_HASH}" MATCHES "^[0-9A-Za-z._+-]+$")
  message(FATAL_ERROR "Invalid VTUNE_LITE_COMMIT_HASH: ${VTUNE_LITE_COMMIT_HASH}")
endif()
if(NOT VTUNE_LITE_COMMIT_HASH)
  find_package(Git QUIET)
  set(_vtune_lite_git_rc 1)
  if(GIT_FOUND)
    execute_process(COMMAND "${GIT_EXECUTABLE}" -C "${PROJECT_SOURCE_DIR}" rev-parse HEAD
                    RESULT_VARIABLE _vtune_lite_git_rc OUTPUT_QUIET ERROR_QUIET)
  endif()
  if(NOT _vtune_lite_git_rc EQUAL 0)
    message(WARNING "Cannot determine git commit hash of ${PROJECT_SOURCE_DIR}; "
                    "the version string will report \"unknown\". Set -DVTUNE_LITE_COMMIT_HASH=<hash> to override.")
  endif()
endif()

macro(GetGitCommitHash TARGET GET_COMMIT_HASH_SCRIPT COMMIT_HASH_FILE_NAME target)

  add_custom_target(${target} ALL DEPENDS ${CMAKE_BINARY_DIR}/${COMMIT_HASH_FILE_NAME})
  add_custom_command(OUTPUT ${CMAKE_BINARY_DIR}/${COMMIT_HASH_FILE_NAME}
                     COMMAND "${Python_EXECUTABLE}" ${GET_COMMIT_HASH_SCRIPT} ${CMAKE_BINARY_DIR} ${COMMIT_HASH_FILE_NAME}
                             "${PROJECT_SOURCE_DIR}" ${VTUNE_LITE_COMMIT_HASH}
                     WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}"
                     VERBATIM)
  add_dependencies(${TARGET} ${target})
endmacro()

if (${BUILD_WITH_ITT})
  if (NOT VTUNE_LITE_FETCH_THIRD_PARTY AND NOT EXISTS "${CMAKE_BINARY_DIR}/ittapi")
    VtuneLiteFetchDisabled("ITT sources (ittapi)"
      "ITT is built from a fetched source tree. Use -DBUILD_WITH_ITT=0 or -DVTUNE_LITE_FETCH_THIRD_PARTY=ON.")
  endif()
  # Download itt source from github repo (ITT_HASH: cmake/ThirdPartyVersions.cmake)
  if (CMAKE_INSTALL_PREFIX AND INSTALL_ITT)
    set (ITT_INSTALL_PATH ${CMAKE_INSTALL_PREFIX})
  endif()
  VtuneLiteBuildITT(${ITT_HASH} "${ITT_INSTALL_PATH}")
endif()

# Perfetto protobuf trace output (built from source into the build tree.
# All of the fetch/build/generate logic lives in
# cmake/Perfetto.cmake; SetupPerfetto() degrades to JSON-only on any failure.
option(BUILD_WITH_PERFETTO "Build with support for Perfetto protobuf trace output" ON)
# The fuzz targets (test/fuzz/cpp, clang only) include the vtune-lite sources, so they build
# here, against the same include paths and generated headers as vtune-lite.
option(VTUNE_LITE_BUILD_FUZZ "Build the libFuzzer targets in test/fuzz/cpp" OFF)
# README.md is installed with the product. For the open-source release the text it
# marks with OSS-STRIP-BEGIN / OSS-STRIP-END is left out (cmake/OssStrip.cmake).
option(VTUNE_LITE_OSS_STRIP_DOCS "Install README.md without its OSS-STRIP-BEGIN/END blocks" OFF)
# The vtune-lite(1) manual page (doc/vtune-lite.1.in) is generated and installed
# with the product by the packaging builds; a plain build leaves it out.
option(VTUNE_LITE_INSTALL_MAN_PAGE "Generate and install the vtune-lite(1) manual page" OFF)
if (BUILD_WITH_PERFETTO)
  include(${PROJECT_SOURCE_DIR}/cmake/Perfetto.cmake)
  SetupPerfetto()  # clears BUILD_WITH_PERFETTO (degrade to JSON-only) on any failure
endif()

add_compile_definitions(BUILD_WITH_PERFETTO=$<BOOL:${BUILD_WITH_PERFETTO}>)

if (BUILD_WITH_MPI)
  find_package(MPI REQUIRED)
  add_library(vtune_lite_mpi SHARED
    "${PROJECT_SOURCE_DIR}/src/mpi/mpi.c")
  VtuneLiteHardening(vtune_lite_mpi)

  target_link_libraries(vtune_lite_mpi
    PUBLIC MPI::MPI_C
    PRIVATE ${CMAKE_BINARY_DIR}/libittnotify.a)
  target_include_directories(vtune_lite_mpi
    PRIVATE "${PROJECT_SOURCE_DIR}"
    PRIVATE "${I_MPI_ROOT}/include"
    PRIVATE "${PROJECT_SOURCE_DIR}/src"
    PRIVATE "${PROJECT_SOURCE_DIR}/src/utils"
    PRIVATE "${PROJECT_SOURCE_DIR}/src/itt"
    PRIVATE "${CMAKE_BINARY_DIR}/ittheaders"
    PRIVATE "${PROJECT_SOURCE_DIR}/src/mpi"
    PRIVATE "${PROJECT_SOURCE_DIR}/src/opencl"
    PRIVATE "${PROJECT_SOURCE_DIR}/src/levelzero")
  if(CMAKE_INCLUDE_PATH)
    target_include_directories(vtune_lite_mpi
      PUBLIC "${CMAKE_INCLUDE_PATH}")
  endif()
endif()


add_library(vtune_lite_tool SHARED
  "${PROJECT_SOURCE_DIR}/src/tracer.cc"
  "${PROJECT_SOURCE_DIR}/src/utils/logger_factory.cc"
)
VtuneLiteHardening(vtune_lite_tool)
link_directories(${ONEAPI_COMPILER_HOME}/lib)

# On Windows the static ittnotify in the profiled application resolves this
# collector's __itt_* overrides by name via GetProcAddress (ittnotify_static.c:
# __itt_api_init -> fill_func_ptr_per_lib). DLL symbols are not exported by
# default on Windows, so without this the lookups return NULL and in-application
# ITT control (__itt_pause/__itt_resume/__itt_detach) silently no-ops. Export
# all symbols so the collector entry points are visible. Linux/ELF exports
# extern symbols by default and is unaffected.
if (WIN32)
  set_target_properties(vtune_lite_tool PROPERTIES WINDOWS_EXPORT_ALL_SYMBOLS ON)
endif()

if (BUILD_WITH_XPTI)
  # Headers only. The collector resolves the dispatcher's entry points at run
  # time (see src/xpti/xpti_collector.h), so it carries no link-time dependency
  # on libxptifw and its SONAME, which differs between oneAPI releases.
  find_package(Xptifw REQUIRED)
  if (Xptifw_FOUND)
    message(STATUS "XPTI found")
    target_include_directories(vtune_lite_tool PRIVATE "${Xptifw_INCLUDE_DIR}")
  endif()
endif()

target_include_directories(vtune_lite_tool
  PRIVATE "${PROJECT_SOURCE_DIR}"
  PRIVATE "${ONEAPI_COMPILER_HOME}/include"
  PRIVATE "${PROJECT_SOURCE_DIR}/src"
  PRIVATE "${PROJECT_SOURCE_DIR}/src/utils"
  PRIVATE "${PROJECT_SOURCE_DIR}/src/opencl"
  PRIVATE "${PROJECT_SOURCE_DIR}/src/levelzero")

if (BUILD_WITH_XPTI)
  target_include_directories(vtune_lite_tool
    PRIVATE "${PROJECT_SOURCE_DIR}/src/xpti")
endif()

if (BUILD_WITH_ITT)
  target_include_directories(vtune_lite_tool
    PRIVATE "${PROJECT_SOURCE_DIR}/src/itt"
    PRIVATE "${CMAKE_BINARY_DIR}/ittheaders")
endif()

if(BUILD_WITH_OMP)
  find_package(OpenMP REQUIRED)
  target_include_directories(vtune_lite_tool
    PRIVATE "$ENV{CMPLR_ROOT}/opt/compiler/include"
    PRIVATE "${PROJECT_SOURCE_DIR}/src/omp")
endif()

target_compile_definitions(vtune_lite_tool PUBLIC VTUNE_LITE_LEVEL_ZERO=1)
if(CMAKE_INCLUDE_PATH)
  target_include_directories(vtune_lite_tool
    PUBLIC "${CMAKE_INCLUDE_PATH}")
endif()

# Link libprotobuf + its headers (vars from SetupPerfetto()); SYSTEM mutes
# protobuf's own warnings.
if (BUILD_WITH_PERFETTO)
  # Generated protobuf TU goes in its own STATIC lib, not vtune_lite_tool directly:
  # WINDOWS_EXPORT_ALL_SYMBOLS auto-exports the target's own objects, and the huge
  # perfetto_trace.pb.cc would blow the MSVC 65535-export cap (LNK1189). Symbols
  # from a linked static lib are not auto-exported, so this keeps exports.def small.
  add_library(vtune_lite_perfetto_proto STATIC ${PERFETTO_PROTO_SRCS})
  VtuneLiteHardening(vtune_lite_perfetto_proto)
  target_include_directories(vtune_lite_perfetto_proto SYSTEM PRIVATE
    "${PROTOBUF_INCLUDE}" "${PERFETTO_GEN_DIR}")
  set_target_properties(vtune_lite_perfetto_proto PROPERTIES POSITION_INDEPENDENT_CODE ON)
  # protobuf::libprotobuf carries the Abseil and utf8_range libraries (and their
  # include directories / definitions) the generated code needs.
  target_link_libraries(vtune_lite_perfetto_proto PUBLIC ${PROTOBUF_TARGET})

  # vtune_lite_tool sources include perfetto_trace.pb.h (via perfettologger.h).
  target_include_directories(vtune_lite_tool SYSTEM PRIVATE
    "${PROTOBUF_INCLUDE}" "${PERFETTO_GEN_DIR}")
  target_link_libraries(vtune_lite_tool vtune_lite_perfetto_proto)
  # Keep the static protobuf/Abseil symbols internal: LD_PRELOADed
  # vtune_lite_tool.so would otherwise interpose on a target's own protobuf or
  # Abseil (e.g. PyTorch) and crash it. --exclude-libs takes archive basenames;
  # ':' separates them (',' would be split into separate linker args by LINKER:).
  if (UNIX AND NOT APPLE AND PROTOBUF_ARCHIVES)
    string(REPLACE ";" ":" _protobuf_archives "${PROTOBUF_ARCHIVES}")
    target_link_options(vtune_lite_tool PRIVATE
      "LINKER:--exclude-libs=${_protobuf_archives}")
  endif()
endif()

if (BUILD_WITH_OPENCL)
  include(OpenCL)
  VtuneLiteFindOpenCLLibrary(vtune_lite_tool)
  VtuneLiteFindOpenCLHeaders(vtune_lite_tool)
endif()

# Needed for both OpenCL tracing and the Level Zero driver extension APIs.
VtuneLiteGetComputeRuntimeHeaders(vtune_lite_tool)

# LEVEL_ZERO_COMMIT_ID: cmake/ThirdPartyVersions.cmake
VtuneLiteGetLevelZeroHeaders(vtune_lite_tool ${LEVEL_ZERO_COMMIT_ID})

# Add IGA support for kernel disassembly.
# Only the IGA C API headers are needed at build time, and only by the vtune-lite
# executable: vtune_lite_tool - the library injected into the traced application -
# collects the kernel records and module binaries but decodes nothing, so it needs
# no IGA header, calls no IGA function and loads no iga64. The disassembly runs in
# vtune-lite, which resolves iga64 dynamically via LibraryLoader on both Windows and
# Linux.
# vtune-lite owns its IGA header fetch (see cmake/HeaderFetch.cmake) so it can pin a
# revision that defines IGA_XE3P_XPC and shield itself from a stale /usr/include/iga.
# The pinned intel-graphics-compiler revision, IGA_COMMIT_ID, is in
# cmake/ThirdPartyVersions.cmake; it is consumed by the
# VtuneLiteGetIGAHeaders(vtune_lite ...) call further down.

FindHeadersPath(vtune_lite_tool "${PROJECT_SOURCE_DIR}/scripts/gen_tracing_common_header.py" "common_header.gen" gen_common_header)
FindHeadersPath(vtune_lite_tool "${PROJECT_SOURCE_DIR}/scripts/gen_tracing_callbacks.py" "tracing.gen" gen_tracing_header)
add_custom_command(OUTPUT "${CMAKE_BINARY_DIR}/tracing.gen" APPEND
  DEPENDS "${PROJECT_SOURCE_DIR}/src/levelzero/ze_collector.h"
          "${PROJECT_SOURCE_DIR}/scripts/gen_tracing_callbacks.py")
FindHeadersPath(vtune_lite_tool "${PROJECT_SOURCE_DIR}/scripts/gen_l0_loader.py" "l0_loader.gen" gen_l0_loader_header)

# gen_l0_loader_header needs extensions from vtune_lite_compute_runtime_headers
add_dependencies(gen_l0_loader_header vtune_lite_compute_runtime_headers)
# gen_tracing_header needs extensions from vtune_lite_compute_runtime_headers for extension API tracing
add_dependencies(gen_tracing_header vtune_lite_compute_runtime_headers)
# gen_common_header needs the Level Zero extension headers staged by vtune_lite_compute_runtime_headers
add_dependencies(gen_common_header vtune_lite_compute_runtime_headers)

target_include_directories(vtune_lite_tool PRIVATE "${L0_INC_PATH}")

# Loader

add_executable(vtune_lite
  "${PROJECT_SOURCE_DIR}/src/vtune_lite.cc"
  "${PROJECT_SOURCE_DIR}/src/utils/logger_factory.cc"
)
VtuneLiteHardening(vtune_lite)
# vtune-lite to depend on gen_l0_loader_header to ensure that it exists
add_dependencies(vtune_lite gen_l0_loader_header)
# The product is branded vtune-lite; the CMake target keeps its internal name.
set_target_properties(vtune_lite PROPERTIES OUTPUT_NAME vtune-lite)

# vtune-lite is where the disassembler actually runs, so it needs the full IGA API - and
# it is the only target that needs it at all. VtuneLiteGetIGAHeaders adds the fetched
# build-dir path with BEFORE so it wins over any stale /usr/include/iga (which may
# predate IGA_XE2), and adds the fetch dependency.
VtuneLiteGetIGAHeaders(vtune_lite ${IGA_COMMIT_ID})

# vtune_lite_tool to depend on vtune_lite to build vtune_lite first and then we can
# remove l0_loader.gen when vtune_lite_tool is built
add_dependencies(vtune_lite_tool vtune_lite)
# The library file names (libvtune_lite_tool.so / vtune_lite_tool.dll and the MPI one)
# come from the target names; keep in sync with LIB_VTUNE_LITE_*_NAME in src/version.h.

if(UNIX)
    include(CMakePushCheckState)
    cmake_push_check_state()
    cmake_reset_check_state()
    include(CheckCXXSourceCompiles)
    set(code
        "#include <filesystem>
        int main()
        {
            return std::filesystem::exists(std::filesystem::path(\"/tmp\"));
        }")
    check_cxx_source_compiles("${code}" FILESYSTEM_JUST_WORKS)
    if(FILESYSTEM_JUST_WORKS)
        set(CXX_STD_FILESYSTEM_EXPERIMENTAL 0)
    else()
    set(code
        "#include <experimental/filesystem>
        int main()
        {
            return std::experimental::filesystem::exists(std::experimental::filesystem::path(\"/tmp\"));
        }")
        set(saved_libs ${CMAKE_REQUIRED_LIBRARIES})
        set(CMAKE_REQUIRED_LIBRARIES ${saved_libs} "-lstdc++fs")
        check_cxx_source_compiles("${code}" FILESYSTEM_NEEDS_LIBSTDCXXFS)
        if (FILESYSTEM_NEEDS_LIBSTDCXXFS)
            set(CXX_STD_FILESYSTEM_EXPERIMENTAL 1)
            target_link_libraries(vtune_lite stdc++fs)
        else()
            set(CMAKE_REQUIRED_LIBRARIES ${saved_libs} "-lc++fs")
            check_cxx_source_compiles("${code}" FILESYSTEM_NEEDS_LIBCXXFS)
            if (FILESYSTEM_NEEDS_LIBCXXFS)
                set(CXX_STD_FILESYSTEM_EXPERIMENTAL 1)
                target_link_libraries(vtune_lite c++fs)
            else()
                message(FATAL_ERROR "C++17 filesystem support is required")
            endif()
        endif()
    endif()
    cmake_pop_check_state()
    target_compile_definitions(vtune_lite PRIVATE CXX_STD_FILESYSTEM_EXPERIMENTAL=${CXX_STD_FILESYSTEM_EXPERIMENTAL})
endif()

set(_use_mpi 1)

if (BUILD_WITH_MPI)
  set(_use_mpi 1)
else()
  set(_use_mpi 0)
endif()
target_compile_definitions(vtune_lite PRIVATE BUILD_WITH_MPI=${_use_mpi})

if(CMAKE_INSTALL_LIBDIR)
  target_compile_definitions(vtune_lite PRIVATE VTUNE_LITE_INSTALL_LIBDIR="${CMAKE_INSTALL_LIBDIR}")
endif()

target_include_directories(vtune_lite
  PRIVATE "${CMAKE_BINARY_DIR}"
  PRIVATE "${PROJECT_SOURCE_DIR}/src"
  PRIVATE "${PROJECT_SOURCE_DIR}/src/levelzero"
  PRIVATE "${PROJECT_SOURCE_DIR}/src/utils"
  PRIVATE "${PROJECT_SOURCE_DIR}")

# IGA headers only (needed by kernel_disassembler.h, which vtune-lite reaches through
# ze_metrics.h). The iga64 shared library is loaded at runtime, so there is nothing to
# link: vtune-lite gets the fetched IGA include path via VtuneLiteGetIGAHeaders() above,
# and only the dlopen/pthread/rt libs remain.
if(UNIX)
  # ${CMAKE_DL_LIBS} provides dlopen()/dlsym(). vtune-lite uses it to load iga64;
  # vtune_lite_tool needs it for the Level Zero loader regardless (ze_loader.h).
  target_link_libraries(vtune_lite pthread ${CMAKE_DL_LIBS} rt)
  target_link_libraries(vtune_lite_tool ${CMAKE_DL_LIBS} rt)
else()
  # BCryptGenRandom() for the random private temporary data folder name.
  # The token/SDDL helpers used for its owner-only DACL live in advapi32,
  # which MSVC links by default.
  target_link_libraries(vtune_lite bcrypt)
endif()

VtuneLiteGetLevelZeroHeaders(vtune_lite ${LEVEL_ZERO_COMMIT_ID})
# The launcher's metric post-processing (ze_metrics.h) uses the driver extension headers too.
VtuneLiteGetComputeRuntimeHeaders(vtune_lite)
GetGitCommitHash(vtune_lite "${PROJECT_SOURCE_DIR}/scripts/get_commit_hash.py" "vtune_lite_commit_hash.h" get_git_commit_hash_vtune_lite)
GetGitCommitHash(vtune_lite_tool "${PROJECT_SOURCE_DIR}/scripts/get_commit_hash.py" "vtune_lite_tool_commit_hash.h" get_git_commit_hash_vtune_lite_tool)

# The fuzz targets include vtune_lite.cc and the collectors, so they need the generated
# headers kept.
if(UNIX AND NOT VTUNE_LITE_BUILD_FUZZ)
  add_custom_command(TARGET vtune_lite POST_BUILD COMMAND "rm" "-rf" "vtune_lite_commit_hash.h")
  add_custom_command(TARGET vtune_lite_tool POST_BUILD COMMAND "rm" "-rf" "vtune_lite_tool_commit_hash.h")
elseif(NOT VTUNE_LITE_BUILD_FUZZ)
  add_custom_command(TARGET vtune_lite POST_BUILD COMMAND "del" "vtune_lite_commit_hash.h")
  add_custom_command(TARGET vtune_lite_tool POST_BUILD COMMAND "del" "vtune_lite_tool_commit_hash.h")
endif()

# Clearning files only for release build, for any other build types lets skip deletion for better debuggability
string(TOLOWER "${CMAKE_BUILD_TYPE}" LOWER_CMAKE_BUILD_TYPE)
if(NOT LOWER_CMAKE_BUILD_TYPE STREQUAL "debug" AND NOT VTUNE_LITE_BUILD_FUZZ)
  if(UNIX)
    add_custom_command(TARGET vtune_lite_tool POST_BUILD COMMAND "rm" "-rf" "common_header.gen")
    add_custom_command(TARGET vtune_lite_tool POST_BUILD COMMAND "rm" "-rf" "tracing.gen")
    add_custom_command(TARGET vtune_lite_tool POST_BUILD COMMAND "rm" "-rf" "tracing.gen.types")
    add_custom_command(TARGET vtune_lite_tool POST_BUILD COMMAND "rm" "-rf" "l0_loader.gen")
  else()
    add_custom_command(TARGET vtune_lite_tool POST_BUILD COMMAND "del" "common_header.gen")
    add_custom_command(TARGET vtune_lite_tool POST_BUILD COMMAND "del" "tracing.gen")
    add_custom_command(TARGET vtune_lite_tool POST_BUILD COMMAND "del" "tracing.gen.types")
    add_custom_command(TARGET vtune_lite_tool POST_BUILD COMMAND "del" "l0_loader.gen")
  endif()
endif()

if(VTUNE_LITE_BUILD_FUZZ)
  add_subdirectory(test/fuzz/cpp)
endif()

# The command-line tools, runnable from the build tree as build/scripts/vtune-lite-<tool>.
# configure_file per module (not file(COPY)) so that editing a module re-copies it
# at the next build. The launcher gets the package location of the install layout
# filled in (@VTUNE_LITE_PYTHON_RELDIR@); in the build tree the package is next to it.
# Relative to the prefix unless CMAKE_INSTALL_DATADIR is absolute; the FULL_
# variables of GNUInstallDirs resolve either form.
set(VTUNE_LITE_PYTHON_DIR "${CMAKE_INSTALL_DATADIR}/vtune-lite/python")
file(RELATIVE_PATH VTUNE_LITE_PYTHON_RELDIR
     "${CMAKE_INSTALL_FULL_BINDIR}" "${CMAKE_INSTALL_FULL_DATADIR}/vtune-lite/python")
file(GLOB_RECURSE _vtune_lite_py_modules CONFIGURE_DEPENDS RELATIVE ${PROJECT_SOURCE_DIR}/scripts
     ${PROJECT_SOURCE_DIR}/scripts/vtune_lite_tools/*.py
     ${PROJECT_SOURCE_DIR}/scripts/vtune_lite_tools/*.ini
     ${PROJECT_SOURCE_DIR}/scripts/vtune_lite_tools/*.json)
foreach(_module ${_vtune_lite_py_modules})
  configure_file(${PROJECT_SOURCE_DIR}/scripts/${_module} ${CMAKE_BINARY_DIR}/scripts/${_module} COPYONLY)
endforeach()
# The interpreter the installed commands run with (their #! line) and that
# byte-compiles their modules at install time. /usr/bin/python3 is what the
# distribution packaging guidelines prescribe; a distribution whose python3 is
# older than the 3.10 the tools need sets it to the newer interpreter it ships
# (e.g. -DVTUNE_LITE_PYTHON=/usr/bin/python3.11) and depends on that package.
set(VTUNE_LITE_PYTHON "/usr/bin/python3" CACHE FILEPATH
    "Python interpreter of the installed vtune-lite-* commands (their #! line)")
# The build-tree copy of the launcher: its #! line set to VTUNE_LITE_PYTHON and
# @VTUNE_LITE_PYTHON_RELDIR@ filled in; the source keeps /usr/bin/python3 so that it
# runs from a checkout. Re-generated when the source changes (CMAKE_CONFIGURE_DEPENDS).
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${PROJECT_SOURCE_DIR}/scripts/vtune-lite-tool)
file(READ ${PROJECT_SOURCE_DIR}/scripts/vtune-lite-tool _vtune_lite_launcher)
string(REGEX REPLACE "^#![^\n]*" "#!${VTUNE_LITE_PYTHON}" _vtune_lite_launcher "${_vtune_lite_launcher}")
string(CONFIGURE "${_vtune_lite_launcher}" _vtune_lite_launcher @ONLY)
file(WRITE ${CMAKE_BINARY_DIR}/scripts/vtune-lite-tool "${_vtune_lite_launcher}")
file(CHMOD ${CMAKE_BINARY_DIR}/scripts/vtune-lite-tool
     PERMISSIONS OWNER_READ OWNER_WRITE OWNER_EXECUTE GROUP_READ GROUP_EXECUTE WORLD_READ WORLD_EXECUTE)
unset(_vtune_lite_launcher)
# The commands installed in bin/: the viewer, the trace merger and the metric
# analyzer. The other modules of the package (summary, categorize, addrasm) are
# run as python3 -m vtune_lite_tools.<module>.
set(VTUNE_LITE_COMMANDS view mergetrace perfmetrics)
foreach(_tool ${VTUNE_LITE_COMMANDS})
  # COPY_ON_ERROR: a copy where symlinks cannot be made (Windows without Developer
  # Mode); the source is absolute so that the copy finds it too.
  file(CREATE_LINK ${CMAKE_BINARY_DIR}/scripts/vtune-lite-tool ${CMAKE_BINARY_DIR}/scripts/vtune-lite-${_tool}
       SYMBOLIC COPY_ON_ERROR)
endforeach()
configure_file(${PROJECT_SOURCE_DIR}/scripts/metrics/config/pvc/ComputeBasic.txt ${CMAKE_BINARY_DIR}/scripts/metrics/config/pvc/ComputeBasic.txt COPYONLY)
configure_file(${PROJECT_SOURCE_DIR}/scripts/metrics/config/pvc/GpuOffload.txt ${CMAKE_BINARY_DIR}/scripts/metrics/config/pvc/GpuOffload.txt COPYONLY)
configure_file(${PROJECT_SOURCE_DIR}/scripts/metrics/config/pvc/MemProfile.txt ${CMAKE_BINARY_DIR}/scripts/metrics/config/pvc/MemProfile.txt COPYONLY)
configure_file(${PROJECT_SOURCE_DIR}/scripts/metrics/config/pvc/L1ProfileReads.txt ${CMAKE_BINARY_DIR}/scripts/metrics/config/pvc/L1ProfileReads.txt COPYONLY)
configure_file(${PROJECT_SOURCE_DIR}/scripts/metrics/config/pvc/L1ProfileWrites.txt ${CMAKE_BINARY_DIR}/scripts/metrics/config/pvc/L1ProfileWrites.txt COPYONLY)
configure_file(${PROJECT_SOURCE_DIR}/scripts/metrics/config/pvc/L1ProfileSlmBankConflicts.txt ${CMAKE_BINARY_DIR}/scripts/metrics/config/pvc/L1ProfileSlmBankConflicts.txt COPYONLY)
configure_file(${PROJECT_SOURCE_DIR}/scripts/metrics/config/bmg/ComputeBasic.txt ${CMAKE_BINARY_DIR}/scripts/metrics/config/bmg/ComputeBasic.txt COPYONLY)
configure_file(${PROJECT_SOURCE_DIR}/scripts/metrics/config/bmg/MemoryProfile.txt ${CMAKE_BINARY_DIR}/scripts/metrics/config/bmg/MemoryProfile.txt COPYONLY)
configure_file(${PROJECT_SOURCE_DIR}/scripts/metrics/config/cri/ComputeBasic.txt ${CMAKE_BINARY_DIR}/scripts/metrics/config/cri/ComputeBasic.txt COPYONLY)

# Installation
# Note: CMake will ignore not relevant DESTINATION (e.g., LIBRARY DESTINATION
# for vtune-lite)
install(TARGETS vtune_lite vtune_lite_tool
        LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR}
                COMPONENT VtuneLite_Runtime
        RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR}
                COMPONENT VtuneLite_Runtime
)

# The command-line tools: the vtune_lite_tools package as a private Python package
# under <prefix>/share/vtune-lite/python and one entry point per tool in bin/
# (vtune-lite-view, ...) - nothing but suffix-free executables in bin/,
# #!/usr/bin/python3, the layout distribution packages require (Debian Policy 10.4,
# Fedora Python guidelines). The entry points are copies of scripts/vtune-lite-tool,
# which picks the tool from the name it runs as and finds the package relative to
# itself, so the install tree relocates.
install(DIRECTORY ${PROJECT_SOURCE_DIR}/scripts/vtune_lite_tools
        DESTINATION ${VTUNE_LITE_PYTHON_DIR}
        COMPONENT VtuneLite_Scripts
        FILES_MATCHING PATTERN "*.py" PATTERN "*.ini" PATTERN "*.json"
        PATTERN "__pycache__" EXCLUDE)
foreach(_tool ${VTUNE_LITE_COMMANDS})
  install(PROGRAMS ${CMAKE_BINARY_DIR}/scripts/vtune-lite-tool
          DESTINATION ${CMAKE_INSTALL_BINDIR} RENAME vtune-lite-${_tool}
          COMPONENT VtuneLite_Scripts)
endforeach()
# Byte-compile the installed package (what Fedora's %py_byte_compile does for a
# private module directory): __pycache__/*.pyc for the interpreter the entry points
# run with (VTUNE_LITE_PYTHON) when this host has it and it is new enough for the
# tools (3.10); otherwise the build's interpreter - with paths recorded relative to
# the install prefix (-s / -p) so the tree relocates. VTUNE_LITE_BYTE_COMPILE=OFF
# skips it: a build whose python3 is not the target's, or a Debian package built
# with dh_python3, which byte-compiles at install time itself and must not ship
# .pyc files.
option(VTUNE_LITE_BYTE_COMPILE "Byte-compile the installed Python modules" ON)
set(VTUNE_LITE_INSTALL_PYTHON "${Python_EXECUTABLE}")
if (EXISTS "${VTUNE_LITE_PYTHON}")
  execute_process(COMMAND "${VTUNE_LITE_PYTHON}" -c "import sys; print('%d.%d' % sys.version_info[:2])"
                  OUTPUT_VARIABLE _vtune_lite_python_version OUTPUT_STRIP_TRAILING_WHITESPACE
                  RESULT_VARIABLE _vtune_lite_python_rc ERROR_QUIET)
  if (_vtune_lite_python_rc EQUAL 0 AND NOT _vtune_lite_python_version VERSION_LESS 3.10)
    set(VTUNE_LITE_INSTALL_PYTHON "${VTUNE_LITE_PYTHON}")
  else()
    message(WARNING "${VTUNE_LITE_PYTHON} (the #! of the vtune-lite-* commands) is Python "
                    "${_vtune_lite_python_version}; the tools need 3.10. Set VTUNE_LITE_PYTHON to a "
                    "newer interpreter, or the installed commands will not run on this host. "
                    "Byte-compiling with ${Python_EXECUTABLE} instead.")
  endif()
endif()
if (VTUNE_LITE_BYTE_COMPILE)
  install(CODE "
    # the installed package, under the install-time prefix unless the datadir is
    # absolute; DESTDIR only on the filesystem path, not on the recorded one
    set(_prefix \"${VTUNE_LITE_PYTHON_DIR}/vtune_lite_tools\")
    if (NOT IS_ABSOLUTE \"\${_prefix}\")
      set(_prefix \"\${CMAKE_INSTALL_PREFIX}/\${_prefix}\")
    endif()
    set(_pkg \"\$ENV{DESTDIR}\${_prefix}\")
    message(STATUS \"Byte-compiling \${_pkg} with ${VTUNE_LITE_INSTALL_PYTHON}\")
    execute_process(COMMAND \"${VTUNE_LITE_INSTALL_PYTHON}\" -m compileall -q -f
                            -s \"\${_pkg}\" -p \"\${_prefix}\" \"\${_pkg}\"
                    RESULT_VARIABLE _rc)
    if (NOT _rc EQUAL 0)
      message(FATAL_ERROR \"byte-compiling \${_pkg} failed (\${_rc})\")
    endif()
  " COMPONENT VtuneLite_Scripts)
endif()

install(DIRECTORY ${PROJECT_SOURCE_DIR}/scripts/metrics/config
        DESTINATION ${CMAKE_INSTALL_SYSCONFDIR}/vtune-lite/metrics
        COMPONENT VtuneLite_Config)

if (BUILD_WITH_MPI)
  install(TARGETS vtune_lite_mpi
          LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR}
                  COMPONENT VtuneLite_Runtime
          RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR}
                  COMPONENT VtuneLite_Runtime
  )
endif()

# License notices for the third-party code built into vtune_lite_tool (Perfetto
# trace protos, protobuf, Abseil, ITT API, and the Level Zero, compute-runtime, IGA and
# OpenCL API headers it compiles against): third-party-programs.txt and the full
# license texts with their version records.
set(VTUNE_LITE_INSTALL_DOCDIR "${CMAKE_INSTALL_DATAROOTDIR}/doc/vtune-lite")
# Third-party notices, vtune-lite's own (outbound) MIT license (next to the
# notices as the SWLC notice guidelines require), the security policy and the
# secure deployment guide, all from the repository root / doc.
install(FILES ${PROJECT_SOURCE_DIR}/third-party-programs.txt
              ${PROJECT_SOURCE_DIR}/LICENSE
              ${PROJECT_SOURCE_DIR}/SECURITY.md
              ${PROJECT_SOURCE_DIR}/doc/secure_deployment.md
        DESTINATION ${VTUNE_LITE_INSTALL_DOCDIR}
        COMPONENT VtuneLite_Runtime)
install(DIRECTORY ${PROJECT_SOURCE_DIR}/third_party/
        DESTINATION ${VTUNE_LITE_INSTALL_DOCDIR}/third_party
        COMPONENT VtuneLite_Runtime
        PATTERN "include" EXCLUDE)  # license and version records only, not the vendored headers
# README.md, generated into the build tree so that the open-source release can
# install it without the text marked for removal, and the images, the ITT guide
# and the example files it refers to, under the same paths as in the
# repository. The links to them are made relative to the installed README.md.
include(${PROJECT_SOURCE_DIR}/cmake/OssStrip.cmake)
vtune_lite_oss_strip("${PROJECT_SOURCE_DIR}/README.md"
                     "${PROJECT_BINARY_DIR}/install_docs/README.md"
                     "${VTUNE_LITE_OSS_STRIP_DOCS}"
                     /doc/images/ /doc/itt.md /examples/kmdprobes/ /examples/metricconfig/)
install(FILES ${PROJECT_BINARY_DIR}/install_docs/README.md
        DESTINATION ${VTUNE_LITE_INSTALL_DOCDIR}
        COMPONENT VtuneLite_Runtime)
install(DIRECTORY ${PROJECT_SOURCE_DIR}/doc/images
        DESTINATION ${VTUNE_LITE_INSTALL_DOCDIR}/doc
        COMPONENT VtuneLite_Runtime)
install(FILES ${PROJECT_SOURCE_DIR}/doc/itt.md
        DESTINATION ${VTUNE_LITE_INSTALL_DOCDIR}/doc
        COMPONENT VtuneLite_Runtime)
install(DIRECTORY ${PROJECT_SOURCE_DIR}/examples/kmdprobes
                  ${PROJECT_SOURCE_DIR}/examples/metricconfig
        DESTINATION ${VTUNE_LITE_INSTALL_DOCDIR}/examples
        COMPONENT VtuneLite_Runtime)

# The manual page: doc/vtune-lite.1.in with the version of src/version.h and the
# date filled in. The date follows SOURCE_DATE_EPOCH when set (reproducible builds).
if (VTUNE_LITE_INSTALL_MAN_PAGE)
  file(STRINGS ${PROJECT_SOURCE_DIR}/src/version.h _vtune_lite_version_line
       REGEX "^#define VTUNE_LITE_VERSION ")
  # file(STRINGS) does not make its input a configure dependency: without this,
  # a new version in the header would leave the page at the old one.
  set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
               ${PROJECT_SOURCE_DIR}/src/version.h)
  string(REGEX REPLACE ".*\"([^\"]+)\".*" "\\1" VTUNE_LITE_VERSION "${_vtune_lite_version_line}")
  if (NOT VTUNE_LITE_VERSION MATCHES "^[0-9]+\\.[0-9]+")
    message(FATAL_ERROR "VTUNE_LITE_VERSION not found in src/version.h: '${_vtune_lite_version_line}'")
  endif()
  string(TIMESTAMP VTUNE_LITE_MAN_DATE "%Y-%m-%d" UTC)
  configure_file(${PROJECT_SOURCE_DIR}/doc/vtune-lite.1.in
                 ${PROJECT_BINARY_DIR}/man/man1/vtune-lite.1 @ONLY)
  install(FILES ${PROJECT_BINARY_DIR}/man/man1/vtune-lite.1
          DESTINATION ${CMAKE_INSTALL_MANDIR}/man1
          COMPONENT VtuneLite_Runtime)
  # One page per installed command (doc/vtune-lite-<tool>.1.in), with the Scripts
  # component that installs the command.
  foreach(_tool ${VTUNE_LITE_COMMANDS})
    configure_file(${PROJECT_SOURCE_DIR}/doc/vtune-lite-${_tool}.1.in
                   ${PROJECT_BINARY_DIR}/man/man1/vtune-lite-${_tool}.1 @ONLY)
    install(FILES ${PROJECT_BINARY_DIR}/man/man1/vtune-lite-${_tool}.1
            DESTINATION ${CMAKE_INSTALL_MANDIR}/man1
            COMPONENT VtuneLite_Scripts)
  endforeach()
endif()

# Markdown only: a source tree can hold other files there, such as Python bytecode.
install(DIRECTORY ${PROJECT_SOURCE_DIR}/skills/vtune-lite
        DESTINATION ${CMAKE_INSTALL_DATAROOTDIR}/vtune-lite/skills
        COMPONENT VtuneLite_Runtime
        FILES_MATCHING PATTERN "*.md")
install(FILES ${PROJECT_SOURCE_DIR}/skills/README.md
        DESTINATION ${VTUNE_LITE_INSTALL_DOCDIR}/skills
        COMPONENT VtuneLite_Runtime)
