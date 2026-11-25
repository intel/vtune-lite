project(source_capture_test CXX)

# Unit test of SourceCapture (--capture-source); needs no GPU.
set(VTUNE_LITE_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../../..")
add_executable(source_capture_test source_capture_test.cpp "${VTUNE_LITE_ROOT}/src/utils/logger_factory.cc")
target_compile_features(source_capture_test PRIVATE cxx_std_17)
target_include_directories(source_capture_test PRIVATE
  "${VTUNE_LITE_ROOT}" "${VTUNE_LITE_ROOT}/src" "${VTUNE_LITE_ROOT}/src/utils")
if(NOT WIN32)
  find_package(Threads REQUIRED)
  target_link_libraries(source_capture_test PRIVATE Threads::Threads)
endif()
if(WIN32)
  # windows.h defines min/max macros that break std::min; the root project does the same.
  target_compile_definitions(source_capture_test PRIVATE NOMINMAX)
endif()

install(TARGETS source_capture_test RUNTIME DESTINATION bin/source_capture COMPONENT source_capture_test)
