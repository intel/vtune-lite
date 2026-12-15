# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: MIT
"""Private subprocess helper: isolate NSS's process-wide database and lifetime."""

import ctypes as c
from pathlib import Path
import os
import sys


class Item(c.Structure):
    _fields_ = [("type", c.c_int), ("data", c.c_void_p), ("len", c.c_uint)]


class Trust(c.Structure):
    _fields_ = [(name, c.c_uint) for name in ("ssl", "email", "object")]


def leaf_trust(database, der, nickname=None):
    nss = c.CDLL("libnss3.so")
    ptr, integer, string = c.c_void_p, c.c_int, c.c_char_p

    def call(name, result, types, *args):
        function = getattr(nss, name)
        function.restype, function.argtypes = result, types
        return function(*args)

    def checked(status):
        if status != 0:
            raise OSError(f"NSS error {call('PORT_GetError', integer, [])}")

    fresh = not (Path(database) / "cert9.db").exists()
    buf = c.create_string_buffer(der)
    item = Item(0, c.cast(buf, ptr), len(der))
    expected = Trust()
    checked(call("CERT_DecodeTrustString", integer, [c.POINTER(Trust), string], c.byref(expected), b"P,,"))
    checked(call("NSS_InitReadWrite" if nickname else "NSS_Init", integer, [string],
                 b"sql:" + os.fsencode(database)))
    try:
        db = call("CERT_GetDefaultCertDB", ptr, [])
        if not db:
            raise OSError("No NSS certificate database")
        if nickname:
            slot = call("PK11_GetInternalKeySlot", ptr, [])
            if not slot:
                raise OSError("No internal NSS slot")
            try:
                if fresh and call("PK11_NeedUserInit", integer, [ptr], slot):
                    checked(call("PK11_InitPin", integer, [ptr, string, string], slot, None, b""))
                checked(call("PK11_ImportDERCert", integer, [ptr, c.POINTER(Item), c.c_ulong, string, integer],
                             slot, c.byref(item), 0, nickname.encode("ascii"), 0))
            finally:
                call("PK11_FreeSlot", None, [ptr], slot)
        cert = call("CERT_FindCertByDERCert", ptr, [ptr, c.POINTER(Item)], db, c.byref(item))
        if not cert:
            if nickname:
                raise OSError("NSS could not find the imported certificate")
            return False
        try:
            if nickname:
                checked(call("CERT_ChangeCertTrust", integer, [ptr, ptr, c.POINTER(Trust)],
                             db, cert, c.byref(expected)))
            actual = Trust()
            checked(call("CERT_GetCertTrust", integer, [ptr, c.POINTER(Trust)], cert, c.byref(actual)))
            return actual.ssl & expected.ssl == expected.ssl
        finally:
            call("CERT_DestroyCertificate", None, [ptr], cert)
    finally:
        checked(call("NSS_Shutdown", integer, []))


if __name__ == "__main__":
    try:
        trusted = leaf_trust(sys.argv[1], sys.stdin.buffer.read(), *sys.argv[2:])
    except (OSError, AttributeError) as error:
        sys.exit(str(error))
    sys.exit(0 if trusted else 2)
