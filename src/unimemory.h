
//==============================================================
// Copyright (C) 2026 Intel Corporation
//
// SPDX-License-Identifier: MIT
// =============================================================

#ifndef VTUNE_LITE_UNIMEMORY_H
#define VTUNE_LITE_UNIMEMORY_H

#include <iostream>
#include <cstdlib>

namespace UniMemory {
  void
  AbortIfOutOfMemory(void *ptr) {
    if (ptr == nullptr) {
      std::cerr << "Out of memory" << std::endl;
      std::abort();
    }
  }

  void
  ExitIfOutOfMemory(void *ptr) {
    if (ptr == nullptr) {
      std::cerr << "Out of memory" << std::endl;
      std::_Exit(-1);
    }
  }
}

#endif // VTUNE_LITE_UNIMEMORY_H
