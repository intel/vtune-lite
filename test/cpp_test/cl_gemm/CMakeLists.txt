project(cl_gemm CXX)

add_executable(cl_gemm main.cc)
add_sycl_to_target(cl_gemm)

target_include_directories(cl_gemm PRIVATE "${PROJECT_SOURCE_DIR}/../../..")
  
target_link_libraries(cl_gemm PRIVATE OpenCL)

# "aot" mode loads this instead of building kKernelSource; its GEMM takes the same
# arguments.
VtuneLiteAddAotBinary(cl_gemm ${PROJECT_SOURCE_DIR}/../gemm_stall_sampling/gemm_single.spv)

install(TARGETS cl_gemm RUNTIME DESTINATION bin/cl_gemm COMPONENT cl_gemm)
