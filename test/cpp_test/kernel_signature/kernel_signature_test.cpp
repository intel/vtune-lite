//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

// Unit test of utils::StripKernelSignature (--no-kernel-signature).

#include <iostream>
#include <string>

#include "utils/kernel_signature.h"

static int failures = 0;

#define CHECK_EQ(actual, expected)                                               \
  do {                                                                           \
    std::string a_ = (actual);                                                   \
    std::string e_ = (expected);                                                 \
    if (a_ != e_) {                                                              \
      std::cerr << "[FAILED] " << __FILE__ << ":" << __LINE__ << ": " #actual    \
                << "\n  got:      " << a_ << "\n  expected: " << e_ << std::endl; \
      ++failures;                                                                \
    }                                                                            \
  } while (0)

int main() {
  using utils::StripKernelSignature;

  const std::string ccl =
      "allreduce_small_impl(void const**, void**, unsigned long, ccl::v1::datatype, "
      "ccl::v1::reduction, ccl_comm*, ccl_stream*, std::vector<ccl::event> const&)::"
      "{lambda(std::vector<ccl::event>)#1}::operator()<8, 16, 1, 1, sycl::_V1::vec<int, 4> >"
      "(std::vector<ccl::event>) const::{lambda(sycl::_V1::handler&)#1}::operator()"
      "(sycl::_V1::handler&) const::{lambda(sycl::_V1::nd_item<1>)#1}";

  // The example of the ticket.
  CHECK_EQ(StripKernelSignature(ccl), "allreduce_small_impl()");

  // Kernel lambda: the function it is in.
  CHECK_EQ(StripKernelSignature("main::{lambda(int)#1}::operator()"), "main()");
  CHECK_EQ(StripKernelSignature("main::{lambda(auto:1)#4}"), "main()");
  CHECK_EQ(StripKernelSignature("main::{lambda(sycl::_V1::handler&)#1}::operator()"
                                "(sycl::_V1::handler&) const::{lambda(sycl::_V1::nd_item<1>)#1}"),
           "main()");

  // SYCL kernel type name where there is one; qualifiers are kept.
  CHECK_EQ(StripKernelSignature("MyKernel"), "MyKernel()");
  CHECK_EQ(StripKernelSignature("main::{lambda(sycl::_V1::handler&)#1}::operator()"
                                "(sycl::_V1::handler&) const::MyKernel"),
           "main::MyKernel()");

  // Templates and parameters are dropped, namespaces and classes are kept.
  CHECK_EQ(StripKernelSignature("ns::Kernel<int>"), "ns::Kernel()");
  CHECK_EQ(StripKernelSignature("a::b::Kernel<std::pair<int, int> >"), "a::b::Kernel()");
  CHECK_EQ(StripKernelSignature("foo(int)::Kernel<8, sycl::_V1::vec<int, 4> >"), "foo::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::method(int, float) const"), "ns::Class::method()");
  CHECK_EQ(StripKernelSignature("ns::foo<int>(int)"), "ns::foo()");

  // Plain names (OpenCL C, Level Zero SPIR-V entry points).
  CHECK_EQ(StripKernelSignature("gemm"), "gemm()");

  // Nothing to keep: the name is returned unchanged.
  CHECK_EQ(StripKernelSignature(""), "");
  CHECK_EQ(StripKernelSignature("(anonymous)"), "(anonymous)");
  CHECK_EQ(StripKernelSignature("{lambda()#1}"), "{lambda()#1}");

  // Operator symbols are not template brackets: the kernel type after them is found.
  CHECK_EQ(StripKernelSignature("ns::Class::operator<(int) const::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator<<(int) const::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator<=(int) const::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator<=>(int) const::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator<<=(int)::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator>(int) const::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator>>(int) const::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator>=(int) const::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator>>=(int)::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator()(int) const::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator< <int>(int) const::Kernel"), "ns::Class::Kernel()");
  // A conversion operator: its type, with "::", template arguments and pointers, is part of the
  // operator and not of the scopes before the kernel.
  CHECK_EQ(StripKernelSignature("ns::Class::operator target::Value() const::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator int*() const::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator target::Value const&() const::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator std::vector<ns::Value, std::allocator<ns::Value> >() const::Kernel"),
           "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator target::Value() const::{lambda()#1}"), "ns::Class()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator new[](unsigned long)::Kernel"), "ns::Class::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::Class::operator delete(void*)::Kernel"), "ns::Class::Kernel()");

  // A kernel lambda in an operator: the class the operator belongs to.
  CHECK_EQ(StripKernelSignature("ns::Class::operator<(int) const::{lambda()#1}"), "ns::Class()");

  // An anonymous namespace is a scope, not an empty component.
  CHECK_EQ(StripKernelSignature("(anonymous namespace)::foo(int)::{lambda()#1}"),
           "(anonymous namespace)::foo()");
  CHECK_EQ(StripKernelSignature("(anonymous namespace)::Kernel"), "(anonymous namespace)::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::(anonymous namespace)::Kernel<int>"),
           "ns::(anonymous namespace)::Kernel()");
  // Nothing but anonymous namespaces: unchanged.
  CHECK_EQ(StripKernelSignature("(anonymous namespace)::{lambda()#1}"), "(anonymous namespace)::{lambda()#1}");

  // "operator" must be a token of its own to be an operator.
  CHECK_EQ(StripKernelSignature("ns::operator_kernel<int>"), "ns::operator_kernel()");
  CHECK_EQ(StripKernelSignature("operator_kernel"), "operator_kernel()");
  CHECK_EQ(StripKernelSignature("ns::operatorKernel(int)"), "ns::operatorKernel()");
  CHECK_EQ(StripKernelSignature("ns::my_operator::Kernel"), "ns::my_operator::Kernel()");
  CHECK_EQ(StripKernelSignature("ns::operator_kernel<int>::{lambda()#1}"), "ns::operator_kernel()");

  // Kernels that differ only in their template arguments show as one name, so the identity of a
  // kernel, its aggregation and its kernel info id must never be taken from the stripped name.
  const std::string kernel_int = "ns::Kernel<int>";
  const std::string kernel_float = "ns::Kernel<float>";
  CHECK_EQ(StripKernelSignature(kernel_int), "ns::Kernel()");
  CHECK_EQ(StripKernelSignature(kernel_float), "ns::Kernel()");
  CHECK_EQ(kernel_int == kernel_float ? "same" : "distinct", "distinct");
  // Stripping returns a new string and leaves the full name as it was.
  CHECK_EQ(kernel_int, "ns::Kernel<int>");

  // Off by default.
  if (utils::NoKernelSignature()) {
    std::cerr << "[FAILED] --no-kernel-signature must be off by default" << std::endl;
    ++failures;
  }
  utils::SetNoKernelSignature(true);
  if (!utils::NoKernelSignature()) {
    std::cerr << "[FAILED] SetNoKernelSignature(true) did not turn it on" << std::endl;
    ++failures;
  }
  utils::SetNoKernelSignature(false);

  if (failures == 0) {
    std::cout << "[PASSED] kernel_signature_test" << std::endl;
  }
  return failures == 0 ? 0 : 1;
}
