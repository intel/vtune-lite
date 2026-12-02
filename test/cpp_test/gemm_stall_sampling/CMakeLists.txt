project(gemm_stall_sampling CXX)

add_executable(gemm_stall_sampling main.cc)

target_include_directories(gemm_stall_sampling PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/../.." "${CMAKE_CURRENT_SOURCE_DIR}/../../..")

if(WIN32)
  VtuneLiteFindL0Library(gemm_stall_sampling)
  VtuneLiteGetLevelZeroHeaders(gemm_stall_sampling ${LEVEL_ZERO_COMMIT_ID})
else()
  target_link_libraries(gemm_stall_sampling PRIVATE ze_loader)
endif()

# The SPIR-V modules are prebuilt, checked in, and copied next to the executable,
# which is where the app loads them from, so scenarios 1-5 need no OpenCL compiler.
# Their OpenCL C sources are in test/resources/kernels/ (gemm_shared.cl is beside
# this file), whose README.md says how to rebuild them. How gemm_shared.spv was
# generated (ocloc command, the build flag it needs) is also in the comment above
# kSharedModule in main.cc.
foreach(spv_module gemm_single gemm_multi gemm_aux gemm_shared)
  add_custom_command(TARGET gemm_stall_sampling PRE_BUILD
                     COMMAND ${CMAKE_COMMAND} -E copy_if_different
                             ${CMAKE_CURRENT_SOURCE_DIR}/${spv_module}.spv
                             ${CMAKE_CURRENT_BINARY_DIR}/${spv_module}.spv)
endforeach()

# Scenario 6 (--capture-source) loads gemm_multi_capture.spv, compiled here from
# test/resources/kernels/gemm_multi.cl rather than checked in: --capture-source copies
# the files a kernel's line table names, and only a module built on this machine names
# files that exist on it. The device compiler (IGC) does not keep the absolute -file
# path in the line table: it records the bare file names (gemm_multi.cl, gemm_helper.h)
# in directory 0, which means the compile unit's DW_AT_comp_dir, here the kernels
# directory. vtune-lite joins the two (CompilationDirectories in source_resolver.h).
# -g, not -gline-tables-only: ocloc records no file name for the latter.
#
# Linux only, like the scenarios. ocloc is used only if a trial compile of the same
# source works at configure time, so an ocloc that is present but broken (e.g. no IGC
# front end library) does not fail the build. Without a working ocloc the module is
# not built and scenario 6 exits with the harness's skip status; scenarios 1-5 are
# unaffected. -DVTUNE_LITE_OCLOC=OFF skips it on purpose (a ...-NOTFOUND value would
# only make find_program search again).
set(GEMM_KERNELS_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../../resources/kernels")
cmake_path(NORMAL_PATH GEMM_KERNELS_DIR)
set(gemm_capture_spv "")
set(gemm_ocloc_works FALSE)
if(NOT WIN32)
  find_program(VTUNE_LITE_OCLOC ocloc HINTS "$ENV{CMPLR_ROOT}/bin"
               DOC "ocloc, to build gemm_stall_sampling's --capture-source module")
  if(VTUNE_LITE_OCLOC)
    set(gemm_ocloc_probe_dir "${CMAKE_CURRENT_BINARY_DIR}/ocloc_probe")
    file(REMOVE_RECURSE "${gemm_ocloc_probe_dir}")
    execute_process(COMMAND "${VTUNE_LITE_OCLOC}" compile -q
                            -file "${GEMM_KERNELS_DIR}/gemm_multi.cl"
                            -spv_only -options "-g -cl-std=CL2.0"
                            -output probe -output_no_suffix -out_dir "${gemm_ocloc_probe_dir}"
                    RESULT_VARIABLE gemm_ocloc_result
                    OUTPUT_QUIET ERROR_QUIET
                    TIMEOUT 120)
    if(gemm_ocloc_result EQUAL 0 AND EXISTS "${gemm_ocloc_probe_dir}/probe.spv")
      set(gemm_ocloc_works TRUE)
    else()
      message(STATUS "${VTUNE_LITE_OCLOC} cannot compile ${GEMM_KERNELS_DIR}/gemm_multi.cl "
                     "(${gemm_ocloc_result})")
    endif()
    file(REMOVE_RECURSE "${gemm_ocloc_probe_dir}")
  endif()
endif()
if(gemm_ocloc_works)
  set(gemm_capture_spv "${CMAKE_CURRENT_BINARY_DIR}/gemm_multi_capture.spv")
  add_custom_command(OUTPUT ${gemm_capture_spv}
                     COMMAND ${VTUNE_LITE_OCLOC} compile -q
                             -file "${GEMM_KERNELS_DIR}/gemm_multi.cl"
                             -spv_only -options "-g -cl-std=CL2.0"
                             -output gemm_multi_capture -output_no_suffix
                             -out_dir "${CMAKE_CURRENT_BINARY_DIR}"
                     DEPENDS "${GEMM_KERNELS_DIR}/gemm_multi.cl" "${GEMM_KERNELS_DIR}/gemm_helper.h"
                     COMMENT "Compiling gemm_multi_capture.spv with ocloc"
                     VERBATIM)
  add_custom_target(gemm_stall_sampling_capture_spv DEPENDS ${gemm_capture_spv})
  add_dependencies(gemm_stall_sampling gemm_stall_sampling_capture_spv)
else()
  message(STATUS
          "No working ocloc: gemm_stall_sampling scenario 6 (--capture-source) will be skipped")
  target_compile_definitions(gemm_stall_sampling PRIVATE GEMM_STALL_SAMPLING_NO_OCLOC)
endif()

install(TARGETS gemm_stall_sampling RUNTIME DESTINATION bin/gemm_stall_sampling COMPONENT gemm_stall_sampling)
install(FILES ${CMAKE_CURRENT_SOURCE_DIR}/gemm_single.spv
              ${CMAKE_CURRENT_SOURCE_DIR}/gemm_multi.spv
              ${CMAKE_CURRENT_SOURCE_DIR}/gemm_aux.spv
              ${CMAKE_CURRENT_SOURCE_DIR}/gemm_shared.spv
              ${gemm_capture_spv}
        DESTINATION bin/gemm_stall_sampling COMPONENT gemm_stall_sampling)
