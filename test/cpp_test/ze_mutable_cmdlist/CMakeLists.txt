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

# Same add_one / multiply_two kernels as ze_graph_api. The copy is a rule with the source as
# dependency, so a changed .spv is copied again by an incremental build.
set(_mutable_spv_src "${PROJECT_SOURCE_DIR}/../ze_graph_api/graph_kernels.spv")
set(_mutable_spv_dst "${CMAKE_CURRENT_BINARY_DIR}/graph_kernels.spv")
add_custom_command(OUTPUT "${_mutable_spv_dst}"
                   COMMAND ${CMAKE_COMMAND} -E copy_if_different "${_mutable_spv_src}" "${_mutable_spv_dst}"
                   DEPENDS "${_mutable_spv_src}")
add_custom_target(ze_mutable_cmdlist_spv ALL DEPENDS "${_mutable_spv_dst}")
add_dependencies(ze_mutable_cmdlist ze_mutable_cmdlist_spv)

install(TARGETS ze_mutable_cmdlist RUNTIME DESTINATION bin/ze_mutable_cmdlist COMPONENT ze_mutable_cmdlist)
install(FILES ${PROJECT_SOURCE_DIR}/../ze_graph_api/graph_kernels.spv
        DESTINATION bin/ze_mutable_cmdlist COMPONENT ze_mutable_cmdlist)
