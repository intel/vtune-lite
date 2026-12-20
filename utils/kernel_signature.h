//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

#ifndef VTUNE_LITE_UTILS_KERNEL_SIGNATURE_H_
#define VTUNE_LITE_UTILS_KERNEL_SIGNATURE_H_

#include <atomic>
#include <cstddef>
#include <string>
#include <vector>

namespace utils {

// --no-kernel-signature: show a kernel by the name of its outermost function,
// without the signature, e.g.
//   allreduce_small_impl(void const**, ...)::{lambda(...)#1}::operator()<8, 16>(...)
// becomes
//   allreduce_small_impl()
// The kernel shape that follows the name in reports is not part of the name and is
// left alone. Off by default: the full demangled name is shown.
inline std::atomic<bool>& NoKernelSignatureFlag() {
  static std::atomic<bool> flag{false};
  return flag;
}

inline void SetNoKernelSignature(bool enabled) { NoKernelSignatureFlag().store(enabled); }

inline bool NoKernelSignature() { return NoKernelSignatureFlag().load(); }

// Whether c can be part of an identifier.
inline bool IsIdentifierChar(char c) {
  return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_' || c == '$';
}

// Whether the keyword "operator" starts at pos as a token of its own, not as the start or
// the end of a longer identifier such as "operator_kernel" or "my_operator".
inline bool IsOperatorKeywordAt(const std::string& s, size_t pos) {
  static const size_t kLength = 8;  // "operator"
  if (s.compare(pos, kLength, "operator") != 0) {
    return false;
  }
  if (pos > 0 && IsIdentifierChar(s[pos - 1])) {
    return false;
  }
  return (pos + kLength >= s.size()) || !IsIdentifierChar(s[pos + kLength]);
}

// The length of the operator symbol that starts at pos ("()", "<", "<<=", "<=>", ...), 0 if
// there is none. The symbols contain brackets that are not brackets of a template or of a
// parameter list, so they must not be counted as such.
inline size_t OperatorSymbolLength(const std::string& s, size_t pos) {
  static const char* const kSymbols[] = {
      "<=>", "<<=", ">>=", "->*", "()", "[]", "<<", ">>", "<=", ">=", "->", "==", "!=", "&&", "||",
      "++",  "--",  "+=",  "-=",  "*=", "/=", "%=", "^=", "&=", "|=", "<",  ">",  "+",  "-",  "*",
      "/",   "%",   "^",   "&",   "|",  "~",  "!",  "=",  ","};
  for (const char* symbol : kSymbols) {
    size_t length = std::char_traits<char>::length(symbol);
    if (s.compare(pos, length, symbol) == 0) {
      return length;
    }
  }
  return 0;
}

// The name without its signature: the qualified name of the kernel, then "()".
//
// The demangled name is split into its top-level "::" components, ignoring "::"
// inside (), <>, {} and []. The symbol of an operator ("operator<", "operator()",
// "operator<<=", ...) is not counted as a bracket, and the type of a conversion operator
// ("operator ns::Value const&()") is not split at its "::". A component is
//   - a lambda         "{lambda(...)#1}"
//   - an operator      "operator()<...>(...) const"
//   - an anonymous namespace "(anonymous namespace)", a scope that is kept
//   - or an identifier "ns", "main", "Kernel<int>", "foo(int)", "operator_kernel<int>"
// If the last component is an identifier, it is the SYCL kernel type name (or the
// function itself) and the result is the identifiers up to it, with their
// template arguments and parameters dropped, e.g. "ns::MyKernel<int>" ->
// "ns::MyKernel()" and "foo(int)::Kernel" -> "foo::Kernel()". Otherwise (the kernel
// is a lambda) it is the identifiers before the first lambda or operator, e.g.
// "allreduce_small_impl(...)::{lambda...}::operator()...::{lambda...}" ->
// "allreduce_small_impl()". A name with no identifier other than anonymous namespaces
// is returned unchanged.
inline std::string StripKernelSignature(const std::string& full_name) {
  static const std::string kAnonymousNamespace = "(anonymous namespace)";

  std::vector<std::string> components;
  std::string current;
  int depth = 0;
  for (size_t i = 0; i < full_name.size(); ++i) {
    char c = full_name[i];
    if (IsOperatorKeywordAt(full_name, i)) {
      // "operator" and its symbol belong to the component as they are.
      size_t symbol = i + 8;
      while (symbol < full_name.size() && full_name[symbol] == ' ') {
        ++symbol;
      }
      size_t symbol_length = OperatorSymbolLength(full_name, symbol);
      if (symbol_length != 0) {
        symbol += symbol_length;
      } else {
        // No symbol: a conversion operator ("operator ns::Value const&()"), "operator new[]" or
        // "operator delete". The type after "operator", with its "::", template arguments and
        // pointers, is part of the operator; it ends at the "(" of the parameter list.
        int type_depth = 0;
        while (symbol < full_name.size()) {
          char t = full_name[symbol];
          if (t == '(' && type_depth == 0) {
            break;
          }
          if (t == '<' || t == '[' || t == '{') {
            ++type_depth;
          } else if ((t == '>' || t == ']' || t == '}') && type_depth > 0) {
            --type_depth;
          }
          ++symbol;
        }
      }
      current.append(full_name, i, symbol - i);
      i = symbol - 1;
      continue;
    }
    if (c == '(' || c == '<' || c == '{' || c == '[') {
      ++depth;
    } else if ((c == ')' || c == '>' || c == '}' || c == ']') && depth > 0) {
      --depth;
    }
    if (depth == 0 && c == ':' && i + 1 < full_name.size() && full_name[i + 1] == ':') {
      components.push_back(current);
      current.clear();
      ++i;
      continue;
    }
    current += c;
  }
  components.push_back(current);

  // Per component: the identifier, or "" for a lambda, an operator or nothing.
  std::vector<std::string> names;
  for (const std::string& comp : components) {
    size_t begin = comp.find_first_not_of(' ');
    if (begin == std::string::npos) {
      names.emplace_back();
    } else if (comp.compare(begin, kAnonymousNamespace.size(), kAnonymousNamespace) == 0) {
      names.push_back(kAnonymousNamespace);
    } else if (comp[begin] == '{' || comp[begin] == '(' || IsOperatorKeywordAt(comp, begin)) {
      names.emplace_back();
    } else {
      size_t end = comp.find_first_of("(<{", begin);
      std::string id = comp.substr(begin, end == std::string::npos ? end : end - begin);
      while (!id.empty() && id.back() == ' ') {
        id.pop_back();
      }
      names.push_back(id);
    }
  }

  // How many leading components form the name.
  size_t count = 0;
  if (!names.empty() && !names.back().empty()) {
    count = names.size();
  } else {
    while (count < names.size() && !names[count].empty()) {
      ++count;
    }
  }
  std::string result;
  bool has_identifier = false;
  for (size_t i = 0; i < count; ++i) {
    if (names[i].empty()) {
      continue;
    }
    if (names[i] != kAnonymousNamespace) {
      has_identifier = true;
    }
    if (!result.empty()) {
      result += "::";
    }
    result += names[i];
  }
  if (!has_identifier) {
    return full_name;
  }
  return result + "()";
}

}  // namespace utils

#endif  // VTUNE_LITE_UTILS_KERNEL_SIGNATURE_H_
