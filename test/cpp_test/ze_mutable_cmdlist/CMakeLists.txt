project(ze_mutable_cmdlist CXX)

add_executable(ze_mutable_cmdlist main.cc)

target_compile_features(ze_mutable_cmdlist PRIVATE cxx_std_17)

target_include_directories(ze_mutable_cmdlist PRIVATE "${PROJECT_SOURCE_DIR}/../.." "${PROJECT_SOURCE_DIR}/../../..")

# The mutable command list API is in the core Level Zero headers shipped with the
# vtune-lite build (VTUNE_LITE_BUILD_ROOT takes precedence, as for ze_graph_api).
if(DEFINED VTUNE_LITE_BUILD_ROOT)
  set(_vtune_lite_build "${VTUNE_LITE_BUILD_ROOT}")
else()
  set(_vtune_lite_build "${PROJECT_SOURCE_DIR}/../../../build")
endif()
target_include_directories(ze_mutable_cmdlist PRIVATE
    "${_vtune_lite_build}/level-zero/include"
    "${_vtune_lite_build}")

if(WIN32)
  VtuneLiteFindL0Library(ze_mutable_cmdlist)
  VtuneLiteGetLevelZeroHeaders(ze_mutable_cmdlist ${LEVEL_ZERO_COMMIT_ID})
else()
  target_link_libraries(ze_mutable_cmdlist PRIVATE ze_loader ${CMAKE_DL_LIBS})
endif()

# Same add_one / multiply_two kernels as ze_graph_api
add_custom_command(TARGET ze_mutable_cmdlist POST_BUILD
                   COMMAND ${CMAKE_COMMAND} -E copy_if_different ${PROJECT_SOURCE_DIR}/../ze_graph_api/graph_kernels.spv ${CMAKE_CURRENT_BINARY_DIR}/graph_kernels.spv)

install(TARGETS ze_mutable_cmdlist RUNTIME DESTINATION bin/ze_mutable_cmdlist COMPONENT ze_mutable_cmdlist)
install(FILES ${PROJECT_SOURCE_DIR}/../ze_graph_api/graph_kernels.spv
        DESTINATION bin/ze_mutable_cmdlist COMPONENT ze_mutable_cmdlist)
