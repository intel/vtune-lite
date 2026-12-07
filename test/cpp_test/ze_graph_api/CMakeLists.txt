project(ze_graph_api CXX)

add_executable(ze_graph_api main.cc)

target_compile_features(ze_graph_api PRIVATE cxx_std_17)

target_include_directories(ze_graph_api PRIVATE "${PROJECT_SOURCE_DIR}/../.." "${PROJECT_SOURCE_DIR}/../../..")

# Include Level Zero headers with Graph extension from vtune-lite build
# The headers are in two locations - check both.
# VTUNE_LITE_BUILD_ROOT (forwarded by test_vtune_lite.py --vtune-lite-build-dir) takes
# precedence over the standalone the repository root build location.
if(DEFINED VTUNE_LITE_BUILD_ROOT)
  set(_vtune_lite_build "${VTUNE_LITE_BUILD_ROOT}")
else()
  set(_vtune_lite_build "${PROJECT_SOURCE_DIR}/../../../build")
endif()
target_include_directories(ze_graph_api PRIVATE
    "${_vtune_lite_build}/level-zero/include"
    "${_vtune_lite_build}"
    "${_vtune_lite_build}/compute-runtime/level_zero/include")

if(WIN32)
  VtuneLiteFindL0Library(ze_graph_api)
  VtuneLiteGetLevelZeroHeaders(ze_graph_api ${LEVEL_ZERO_COMMIT_ID})
else()
  target_link_libraries(ze_graph_api PRIVATE ze_loader ${CMAKE_DL_LIBS})
endif()

# Copy the graph_kernels SPV (add_one, multiply_two)
add_custom_command(TARGET ze_graph_api POST_BUILD
                   COMMAND ${CMAKE_COMMAND} -E copy_if_different ${PROJECT_SOURCE_DIR}/graph_kernels.spv ${CMAKE_CURRENT_BINARY_DIR}/graph_kernels.spv)

install(TARGETS ze_graph_api RUNTIME DESTINATION bin/ze_graph_api COMPONENT ze_graph_api)
install(FILES ${PROJECT_SOURCE_DIR}/graph_kernels.spv
        DESTINATION bin/ze_graph_api COMPONENT ze_graph_api)
