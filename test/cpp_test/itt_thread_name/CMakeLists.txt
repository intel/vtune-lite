project(itt_thread_name CXX)

add_executable(itt_thread_name main.cc)
target_compile_features(itt_thread_name PRIVATE cxx_std_17)

# The ITT headers and static library come from the main vtune-lite build, as in
# internal_conditional_trace.
if(DEFINED VTUNE_LITE_BUILD_ROOT)
  set(VTUNE_LITE_BUILD_DIR "${VTUNE_LITE_BUILD_ROOT}")
else()
  set(VTUNE_LITE_BUILD_DIR "${CMAKE_SOURCE_DIR}/../../build")
endif()

target_include_directories(itt_thread_name PRIVATE "${VTUNE_LITE_BUILD_DIR}/ittapi/include")

if(WIN32 AND EXISTS "${VTUNE_LITE_BUILD_DIR}/libittnotify.lib")
  set(ITTNOTIFY_LIB "${VTUNE_LITE_BUILD_DIR}/libittnotify.lib")
elseif(WIN32 AND EXISTS "${VTUNE_LITE_BUILD_DIR}/ittapi/bin/libittnotify.lib")
  set(ITTNOTIFY_LIB "${VTUNE_LITE_BUILD_DIR}/ittapi/bin/libittnotify.lib")
elseif(EXISTS "${VTUNE_LITE_BUILD_DIR}/libittnotify.a")
  set(ITTNOTIFY_LIB "${VTUNE_LITE_BUILD_DIR}/libittnotify.a")
elseif(EXISTS "${VTUNE_LITE_BUILD_DIR}/ittapi/bin/libittnotify.a")
  set(ITTNOTIFY_LIB "${VTUNE_LITE_BUILD_DIR}/ittapi/bin/libittnotify.a")
else()
  message(FATAL_ERROR "itt_thread_name: ittnotify library not found under ${VTUNE_LITE_BUILD_DIR}")
endif()
target_link_libraries(itt_thread_name "${ITTNOTIFY_LIB}")

# Level Zero for the "l0" mode, as in event_thread.
if(WIN32)
  VtuneLiteFindL0Library(itt_thread_name)
  VtuneLiteGetLevelZeroHeaders(itt_thread_name ${LEVEL_ZERO_COMMIT_ID})
else()
  target_link_libraries(itt_thread_name ze_loader dl pthread)
endif()

install(TARGETS itt_thread_name RUNTIME DESTINATION bin/itt_thread_name COMPONENT itt_thread_name)
