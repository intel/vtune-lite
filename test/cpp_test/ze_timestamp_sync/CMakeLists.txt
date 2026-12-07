project(ze_timestamp_sync CXX)

add_executable(ze_timestamp_sync main.cpp)

target_compile_features(ze_timestamp_sync PRIVATE cxx_std_17)

target_include_directories(ze_timestamp_sync PRIVATE "${PROJECT_SOURCE_DIR}/../.." "${PROJECT_SOURCE_DIR}/../../..")

# Reuse the ITT headers and static library produced by the main vtune-lite build,
# VTUNE_LITE_BUILD_ROOT (forwarded by test_vtune_lite.py --vtune-lite-build-dir) takes
# precedence, so builds outside the standalone the repository root layout (e.g. the
# repository's top-level build) can point at their vtune-lite build directory.
if(DEFINED VTUNE_LITE_BUILD_ROOT)
  set(VTUNE_LITE_BUILD_DIR "${VTUNE_LITE_BUILD_ROOT}")
else()
  set(VTUNE_LITE_BUILD_DIR "${CMAKE_SOURCE_DIR}/../../build")
endif()

target_include_directories(ze_timestamp_sync PRIVATE "${VTUNE_LITE_BUILD_DIR}/ittapi/include")

# The ittnotify static library name/location differs by platform:
#   Linux:   ${VTUNE_LITE_BUILD_DIR}/libittnotify.a   (also ittapi/bin/libittnotify.a)
#   Windows: ${VTUNE_LITE_BUILD_DIR}/libittnotify.lib
if(WIN32 AND EXISTS "${VTUNE_LITE_BUILD_DIR}/libittnotify.lib")
  set(ITTNOTIFY_LIB "${VTUNE_LITE_BUILD_DIR}/libittnotify.lib")
elseif(WIN32 AND EXISTS "${VTUNE_LITE_BUILD_DIR}/ittapi/bin/libittnotify.lib")
  set(ITTNOTIFY_LIB "${VTUNE_LITE_BUILD_DIR}/ittapi/bin/libittnotify.lib")
elseif(EXISTS "${VTUNE_LITE_BUILD_DIR}/libittnotify.a")
  set(ITTNOTIFY_LIB "${VTUNE_LITE_BUILD_DIR}/libittnotify.a")
elseif(EXISTS "${VTUNE_LITE_BUILD_DIR}/ittapi/bin/libittnotify.a")
  set(ITTNOTIFY_LIB "${VTUNE_LITE_BUILD_DIR}/ittapi/bin/libittnotify.a")
else()
  message(FATAL_ERROR "ze_timestamp_sync: ittnotify library not found under ${VTUNE_LITE_BUILD_DIR}")
endif()
target_link_libraries(ze_timestamp_sync "${ITTNOTIFY_LIB}")

if(WIN32)
  VtuneLiteFindL0Library(ze_timestamp_sync)
  VtuneLiteGetLevelZeroHeaders(ze_timestamp_sync ${LEVEL_ZERO_COMMIT_ID})
else()
  target_link_libraries(ze_timestamp_sync ze_loader ${CMAKE_DL_LIBS})
endif()

# TimestampSyncKernel, built from timestamp_sync.cl with
# "ocloc compile -file timestamp_sync.cl -spv_only -device <device>".
add_custom_command(TARGET ze_timestamp_sync POST_BUILD
                   COMMAND ${CMAKE_COMMAND} -E copy_if_different ${PROJECT_SOURCE_DIR}/timestamp_sync.spv ${CMAKE_CURRENT_BINARY_DIR}/timestamp_sync.spv)

install(TARGETS ze_timestamp_sync RUNTIME DESTINATION bin/ze_timestamp_sync COMPONENT ze_timestamp_sync)
install(FILES ${PROJECT_SOURCE_DIR}/timestamp_sync.spv
        DESTINATION bin/ze_timestamp_sync COMPONENT ze_timestamp_sync)
