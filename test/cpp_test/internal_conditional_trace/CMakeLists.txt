project(internal_conditional_trace CXX)

add_executable(internal_conditional_trace conditional.cc)
add_sycl_to_target(internal_conditional_trace)

# Reuse the ITT headers and static library produced by the main vtune-lite build,
# so the workload can emit __itt_resume / __itt_pause / __itt_detach.
# VTUNE_LITE_BUILD_ROOT (forwarded by test_vtune_lite.py --vtune-lite-build-dir) takes
# precedence, so builds outside the standalone the repository root layout (e.g. the
# repository's top-level build) can point at their vtune-lite build directory.
if(DEFINED VTUNE_LITE_BUILD_ROOT)
  set(VTUNE_LITE_BUILD_DIR "${VTUNE_LITE_BUILD_ROOT}")
else()
  set(VTUNE_LITE_BUILD_DIR "${CMAKE_SOURCE_DIR}/../../build")
endif()

target_include_directories(internal_conditional_trace PRIVATE "${VTUNE_LITE_BUILD_DIR}/ittapi/include")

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
  message(FATAL_ERROR "internal_conditional_trace: ittnotify library not found under ${VTUNE_LITE_BUILD_DIR}")
endif()
target_link_libraries(internal_conditional_trace PRIVATE "${ITTNOTIFY_LIB}")

if(NOT WIN32)
  target_link_libraries(internal_conditional_trace PRIVATE dl)
endif()

# Env-var control path (VTUNE_LITE_ENABLE_COLLECTION = 1/0/-1): works on Linux AND
# Windows. The "env" argument selects this path; -t points the gold lookup at
# internal_conditional_trace so it reuses the same gold file.

# ITT-API control path (__itt_resume/pause/detach): works on Linux AND Windows.
# vtune_lite_tool.dll exports its __itt_* collector symbols (see
# WINDOWS_EXPORT_ALL_SYMBOLS in the main CMakeLists), so the statically-linked
# ittnotify in the app resolves the collector and the control takes effect.

install(TARGETS internal_conditional_trace RUNTIME DESTINATION bin/internal_conditional_trace COMPONENT internal_conditional_trace)
