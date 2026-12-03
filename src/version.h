#ifndef VTUNE_LITE_VERSION_H_
#define VTUNE_LITE_VERSION_H_

#define VTUNE_LITE_VERSION  "3.0.0"

std::string get_version();

#if !defined(_WIN32) && (defined(__gnu_linux__) || defined(__unix__))
#define LIB_VTUNE_LITE_TOOL_NAME  "libvtune_lite_tool.so"
#define LIB_VTUNE_LITE_MPI_NAME   "libvtune_lite_mpi.so"
#else /* !defined(_WIN32) && (defined(__gnu_linux__) || defined(__unix__)) */
#define LIB_VTUNE_LITE_TOOL_NAME  "vtune_lite_tool.dll"
#define LIB_VTUNE_LITE_MPI_NAME   "vtune_lite_mpi.dll"
#endif /* !defined(_WIN32) && (defined(__gnu_linux__) || defined(__unix__)) */

#endif /* VTUNE_LITE_VERSION_H_ */
