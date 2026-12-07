project(sanitize_path_test CXX)

# Unit test of LoggerFactory::SanitizePathComponent; needs no GPU.
set(VTUNE_LITE_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../../..")
add_executable(sanitize_path_test sanitize_path_test.cpp "${VTUNE_LITE_ROOT}/src/utils/logger_factory.cc")
target_compile_features(sanitize_path_test PRIVATE cxx_std_17)
target_include_directories(sanitize_path_test PRIVATE
  "${VTUNE_LITE_ROOT}" "${VTUNE_LITE_ROOT}/src" "${VTUNE_LITE_ROOT}/src/utils")
if(NOT WIN32)
  find_package(Threads REQUIRED)
  target_link_libraries(sanitize_path_test PRIVATE Threads::Threads)
endif()

install(TARGETS sanitize_path_test RUNTIME DESTINATION bin/sanitize_path COMPONENT sanitize_path_test)
