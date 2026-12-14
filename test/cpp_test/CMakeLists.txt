
cmake_minimum_required(VERSION 3.22)

if(WIN32)
  set(CMAKE_C_COMPILER "$ENV{CMPLR_ROOT}/bin/icx.exe")
  set(CMAKE_CXX_COMPILER "$ENV{CMPLR_ROOT}/bin/icx.exe")
else()
  set(CMAKE_C_COMPILER "$ENV{CMPLR_ROOT}/bin/icx")
  set(CMAKE_CXX_COMPILER "$ENV{CMPLR_ROOT}/bin/icpx")
endif()

project(VtuneLiteTest C CXX)

# vtune-lite's own cmake modules, included once so every workload can use them:
# the pinned Level Zero headers (HeaderFetch) and, on Windows, the loader
# import library (LevelZero).
include("${PROJECT_SOURCE_DIR}/../../cmake/HeaderFetch.cmake")
if(WIN32)
  include("${PROJECT_SOURCE_DIR}/../../cmake/LevelZero.cmake")
endif()

find_package(Python 3.10 COMPONENTS Interpreter REQUIRED)

# Some compiler distributions ship an IntelSYCLConfig.cmake whose SYCL
# feature test fails even though icpx -fsycl works. With this option ON,
# add_sycl_to_target() applies plain -fsycl instead of using the package.
option(VTUNE_LITE_PLAIN_SYCL
  "Use plain -fsycl flags instead of the IntelSYCL cmake package" OFF)
if (VTUNE_LITE_PLAIN_SYCL)
  function(add_sycl_to_target target)
    target_compile_options(${target} PRIVATE -fsycl)
    target_link_options(${target} PRIVATE -fsycl)
  endfunction()
else()
  find_package(IntelSYCL REQUIRED)
endif()

# L0 version required
# LEVEL_ZERO_COMMIT_ID: cmake/ThirdPartyVersions.cmake (loaded by HeaderFetch.cmake)

# Workloads are built here and installed (test_vtune_lite.py runs
# cmake --install --prefix <vtune-lite build>/test) into bin/<workload>/, one
# directory per workload, together with its data files (.spv kernels are loaded
# from next to the executable). Install a new workload the same way:
#   install(TARGETS <name> RUNTIME DESTINATION bin/<name> COMPONENT <name>)
# Keep the link-time library paths so the installed binaries run like the
# built ones.
set(CMAKE_INSTALL_RPATH_USE_LINK_PATH ON)

#set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -Werror")

# AOT (native) builds of checked-in SPIR-V, for the --aot stall-sampling tests. More
# than one target, so ocloc emits a fat binary - an ar archive of per-target zebins -
# which is the format those tests exist for. With a single target ocloc writes a plain
# zebin, as <output>.bin, so at least two known targets are needed. Otherwise nothing is
# generated, and the AOT tests are skipped (their workloads exit 77 on the missing file).
# The OpenCL collector takes only the zebin built for the device's exact IP version from
# a fat binary, so every GPU the tests run on needs its own target: ocloc's "bmg" is
# BMG-G21, and BMG-G31 is a separate one. The workloads skip on a GPU with none.
set(VTUNE_LITE_TEST_AOT_DEVICES "pvc,bmg,bmg-g31" CACHE STRING "ocloc -device list for AOT test binaries")
find_program(OCLOC_EXECUTABLE ocloc)
# The targets of VTUNE_LITE_TEST_AOT_DEVICES this ocloc knows, comma-separated, and their
# IP versions (packed as CL_DEVICE_IP_VERSION_INTEL and ze_device_ip_version_ext_t are),
# comma-separated. An older ocloc rejects the whole -device list for one target it does
# not know (bmg-g31, say), so each is checked with "ocloc ids <target>", which fails for
# an unknown one (ocloc has had it since 2022, before its BMG support) and otherwise
# prints the target's IP versions, one major.minor.revision per line.
set(VTUNE_LITE_TEST_AOT_TARGETS "")
set(VTUNE_LITE_TEST_AOT_IP_VERSIONS "")
if(NOT OCLOC_EXECUTABLE)
  message(STATUS "ocloc not found: no AOT test binaries, the AOT tests will be skipped")
else()
  string(REPLACE "," ";" aot_requested "${VTUNE_LITE_TEST_AOT_DEVICES}")
  set(aot_known "")
  set(aot_unknown "")
  set(aot_ip_versions "")
  foreach(aot_target IN LISTS aot_requested)
    # A timeout sets aot_status to a message, so the target counts as unknown
    execute_process(COMMAND ${OCLOC_EXECUTABLE} ids ${aot_target}
                    RESULT_VARIABLE aot_status OUTPUT_VARIABLE aot_ids ERROR_QUIET
                    TIMEOUT 60)
    set(aot_target_ip_versions "")
    if(aot_status EQUAL 0)
      string(REPLACE "\n" ";" aot_id_lines "${aot_ids}")
      foreach(aot_id_line IN LISTS aot_id_lines)
        string(STRIP "${aot_id_line}" aot_id_line)
        if(aot_id_line MATCHES "^([0-9]+)\\.([0-9]+)\\.([0-9]+)$")
          math(EXPR aot_ip_version
               "(${CMAKE_MATCH_1} << 22) | (${CMAKE_MATCH_2} << 14) | ${CMAKE_MATCH_3}"
               OUTPUT_FORMAT HEXADECIMAL)
          list(APPEND aot_target_ip_versions ${aot_ip_version})
        endif()
      endforeach()
    endif()
    if(aot_target_ip_versions)
      list(APPEND aot_known ${aot_target})
      list(APPEND aot_ip_versions ${aot_target_ip_versions})
    else()
      list(APPEND aot_unknown ${aot_target})
    endif()
  endforeach()
  if(aot_unknown)
    string(REPLACE ";" "," aot_unknown "${aot_unknown}")
    message(STATUS "${OCLOC_EXECUTABLE} does not know AOT target(s) ${aot_unknown}: "
                   "they are left out of the AOT test binaries")
  endif()
  list(LENGTH aot_known aot_known_count)
  if(aot_known_count GREATER_EQUAL 2)
    string(REPLACE ";" "," VTUNE_LITE_TEST_AOT_TARGETS "${aot_known}")
    string(REPLACE ";" "," VTUNE_LITE_TEST_AOT_IP_VERSIONS "${aot_ip_versions}")
  else()
    message(STATUS "${OCLOC_EXECUTABLE} knows fewer than two of the AOT targets: no AOT test "
                   "binaries, the AOT tests will be skipped")
  endif()
endif()
# The ocloc build of spv, installed next to target, which reads the IP versions built
# from VTUNE_LITE_TEST_AOT_IP_VERSIONS (empty without a build).
function(VtuneLiteAddAotBinary target spv)
  target_compile_definitions(${target} PRIVATE
                             "VTUNE_LITE_TEST_AOT_IP_VERSIONS=${VTUNE_LITE_TEST_AOT_IP_VERSIONS}")
  get_filename_component(name ${spv} NAME_WE)
  if(NOT VTUNE_LITE_TEST_AOT_TARGETS)
    # Remove the .aot an earlier install left, so the tests skip instead of loading it
    install(CODE "file(REMOVE \"\$ENV{DESTDIR}\${CMAKE_INSTALL_PREFIX}/bin/${target}/${name}.aot\")"
            COMPONENT ${target})
    return()
  endif()
  # Rebuilt when the target list or ocloc changes, not only the .spv
  set(stamp ${CMAKE_CURRENT_BINARY_DIR}/aot_targets.stamp)
  file(CONFIGURE OUTPUT ${stamp}
       CONTENT "${OCLOC_EXECUTABLE} ${VTUNE_LITE_TEST_AOT_TARGETS}\n")
  add_custom_command(OUTPUT ${CMAKE_CURRENT_BINARY_DIR}/${name}.aot
                     COMMAND ${OCLOC_EXECUTABLE} compile -q -spirv_input -file ${spv}
                             -device ${VTUNE_LITE_TEST_AOT_TARGETS} -options -g
                             -output_no_suffix -output ${name}.aot
                             -out_dir ${CMAKE_CURRENT_BINARY_DIR}
                     DEPENDS ${spv} ${OCLOC_EXECUTABLE} ${stamp} VERBATIM)
  target_sources(${target} PRIVATE ${CMAKE_CURRENT_BINARY_DIR}/${name}.aot)
  # The tests run the installed binary, which loads the .aot from its own directory
  install(FILES ${CMAKE_CURRENT_BINARY_DIR}/${name}.aot
          DESTINATION bin/${target} COMPONENT ${target})
endfunction()


add_subdirectory(cl_gemm)
add_subdirectory(conditional_trace)
add_subdirectory(dpc_gemm)
add_subdirectory(device_and_rank_to_sample)
add_subdirectory(event_reset)
add_subdirectory(event_thread)
add_subdirectory(gemm_stall_sampling)
add_subdirectory(graph)
add_subdirectory(grf)
# internal_conditional_trace exercises the in-application stop control
# (__itt_detach / VTUNE_LITE_ENABLE_COLLECTION).
add_subdirectory(internal_conditional_trace)
add_subdirectory(kernel_signature)
add_subdirectory(metric_config)
add_subdirectory(sanitize_path)
add_subdirectory(timestamp_anchor)
add_subdirectory(security)
if(NOT WIN32)
  add_subdirectory(shared_memory)
endif()
if(WIN32)
  add_subdirectory(windows_cmdline)
endif()
add_subdirectory(omp_gemm)
add_subdirectory(omp_cpu_gemm)
add_subdirectory(sycl_graph_with_v2_adaptor)
add_subdirectory(temporal)
add_subdirectory(ze_gemm)
add_subdirectory(ze_graph_api)
add_subdirectory(ze_counterbased_events)
add_subdirectory(ze_timestamp_sync)
add_subdirectory(host_timestamp)
