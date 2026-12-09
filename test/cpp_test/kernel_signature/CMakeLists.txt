project(kernel_signature_test CXX)

# Unit test of utils::StripKernelSignature (--no-kernel-signature); needs no GPU.
set(VTUNE_LITE_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../../..")
add_executable(kernel_signature_test kernel_signature_test.cpp)
target_compile_features(kernel_signature_test PRIVATE cxx_std_17)
target_include_directories(kernel_signature_test PRIVATE "${VTUNE_LITE_ROOT}")

install(TARGETS kernel_signature_test RUNTIME DESTINATION bin/kernel_signature COMPONENT kernel_signature_test)
