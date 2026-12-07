project(host_timestamp CXX)

add_executable(host_timestamp main.cpp)

target_compile_features(host_timestamp PRIVATE cxx_std_17)

target_include_directories(host_timestamp PRIVATE "${PROJECT_SOURCE_DIR}/../../../src" "${PROJECT_SOURCE_DIR}/../../..")

install(TARGETS host_timestamp RUNTIME DESTINATION bin/host_timestamp COMPONENT host_timestamp)
