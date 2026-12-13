project(child_follow_test CXX)

# Unit test of the child-process following helpers in utils/child_follow.h
# (prologue decoding for the CreateProcess hook, environment merging, ...).
# Pure logic, no GPU, runs on every platform.
add_executable(child_follow_test child_follow_test.cc)
target_compile_features(child_follow_test PRIVATE cxx_std_17)
# Repo root, for #include "utils/child_follow.h".
target_include_directories(child_follow_test PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/../../..")

install(TARGETS child_follow_test RUNTIME DESTINATION bin/child_follow COMPONENT child_follow_test)
