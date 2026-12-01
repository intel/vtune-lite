__kernel void TimestampSyncKernel(__global unsigned int* counter) {
  counter[get_global_id(0)] += 1;
}
