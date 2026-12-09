# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: MIT
"""Browser access to one launch of a loopback metrics service."""

from contextlib import contextmanager, nullcontext
import errno
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import sys
import tempfile
import webbrowser


_KEY_BYTES = 32
_KEY_PATTERN = rf"[A-Za-z0-9_-]{{{(_KEY_BYTES * 8 + 5) // 6}}}"  # unpadded base64url
_TRACE_PATTERN = rf"/{_KEY_PATTERN}/trace[.](?:json|pftrace)"
_PERFETTO = "https://ui.perfetto.dev/#!/?url=http://127.0.0.1:9001"
_DIR_PREFIX = "vtune-lite-view-"
_WINDOWS_ACES = "(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)"


def new_key():
    return secrets.token_urlsafe(_KEY_BYTES)


def private_route(key):
    if not re.fullmatch(_KEY_PATTERN, key):
        raise ValueError("Invalid metrics grant")
    return "/_vtl/" + key


def _validate_trace_route(route):
    if not re.fullmatch(_TRACE_PATTERN, route):
        raise ValueError("Invalid trace route for browser launch")


# Keep the capability in origin-scoped storage, not a localhost cookie (cookies
# would also be sent to unrelated services on other localhost ports).
BRIDGE = """<!doctype html><meta charset=utf-8><meta name=referrer content=no-referrer>
<title>VTune Lite metrics</title><p id=message>Open the private unlock link printed by VTune Lite.</p>
<script>
(async () => {
    const slot = 'vtune-lite-metrics';
    const keyPattern = /^@KEY@$/;
    const tracePattern = /^@TRACE@$/;
    const message = document.getElementById('message');
    async function validGrant(key) {
        if (!keyPattern.test(key)) return false;
        const response = await fetch('/_unlock', {
            method: 'POST', headers: {'X-VTune-Grant': key}, mode: 'same-origin',
            redirect: 'error', credentials: 'omit', cache: 'no-store'
        });
        return response.status === 204;
    }
    if (location.pathname === '/_unlock') {
        const [key, trace] = location.hash.slice(1).split(':');
        history.replaceState(null, '', '/_unlock');
        if (!await validGrant(key)) return;
        localStorage.setItem(slot, key);
        message.textContent =
            'Unlocked. Open the dashboard or a metrics link from your trace in this browser.';
        if (trace && tracePattern.test(trace)) location.replace('@PERFETTO@' + trace);
    } else if (location.protocol === 'http:' && location.hostname === 'localhost') {
        // Recorded links use localhost; credentials belong only to the bound IPv4 origin.
        location.replace('http://127.0.0.1:' + location.port + location.pathname + location.search);
    } else if (!location.pathname.startsWith('/_vtl/')) {
        const key = localStorage.getItem(slot) || '';
        if (await validGrant(key)) location.replace('/_vtl/' + key + location.pathname + location.search);
    }
})().catch(() => {
    document.getElementById('message').textContent =
        'Could not unlock metrics. Open the private unlock link for the current run.';
});
</script>""".replace("@KEY@", _KEY_PATTERN).replace(
    "@TRACE@", _TRACE_PATTERN.replace("/", r"\/")
).replace("@PERFETTO@", _PERFETTO)


def _windows_private_mkdir(path):
    # Older Python 3.10+ patch releases ignore mkdir's mode on Windows. Set
    # the protected, inheritable DACL at creation, not after writing a grant.
    import ctypes
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", w.DWORD), ("descriptor", w.LPVOID), ("inherit", w.BOOL)]

    def check(ok):
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    volume = ctypes.create_unicode_buffer(32768)
    check(kernel.GetVolumePathNameW(str(path.parent), volume, len(volume)))
    flags = w.DWORD()
    check(kernel.GetVolumeInformationW(volume, None, 0, None, None, ctypes.byref(flags), None, 0))
    if not flags.value & 0x8:  # FILE_PERSISTENT_ACLS (not FAT/exFAT)
        raise PermissionError("Private browser pages require a filesystem supporting Windows ACLs")

    descriptor = w.LPVOID()
    # Same principals as CPython's Windows implementation of mkdir(0o700).
    check(advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        "D:P" + _WINDOWS_ACES, 1, ctypes.byref(descriptor), None))
    try:
        attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        check(kernel.CreateDirectoryW(str(path), ctypes.byref(attributes)))
    finally:
        kernel.LocalFree(descriptor)


def _check_windows_directory(directory):
    """Verify ownership and protection without repairing an existing ACL."""
    import ctypes
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    descriptor, owner = w.LPVOID(), w.LPVOID()
    status = advapi.GetNamedSecurityInfoW(str(directory), 1, 5, ctypes.byref(owner), None,
                                          None, None, ctypes.byref(descriptor))
    if status:
        raise ctypes.WinError(status)
    try:
        # TOKEN_USER starts with a SID pointer. The process token pseudo-handle
        # is supported on all versions of Windows that support Python 3.10+.
        token, size = w.HANDLE(-4), w.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
        data = ctypes.create_string_buffer(size.value)
        if not advapi.GetTokenInformation(token, 1, data, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        user = w.LPVOID(ctypes.cast(data, ctypes.POINTER(w.LPVOID))[0])
        if not (advapi.EqualSid(user, owner) or advapi.IsWellKnownSid(owner, 26)):  # Administrators
            raise PermissionError("Private page directory has an unexpected owner")

        sddl = w.LPWSTR()
        if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                descriptor, 1, 4, ctypes.byref(sddl), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            flags, _, rules = sddl.value.partition("(")
            rules_match = sorted(("(" + rules).split(")")) == sorted(_WINDOWS_ACES.split(")"))
            if flags not in ("D:P", "D:PAI") or not rules_match:
                raise PermissionError("Private page directory has an unexpected DACL")
        finally:
            kernel.LocalFree(sddl)
    finally:
        kernel.LocalFree(descriptor)


def _check_posix_parent(parent):
    # A writable ancestor could allow another account to replace the directory
    # after mkdir but before the browser opens its file URI.
    for path in (*reversed(parent.parents), parent):
        info = path.stat()
        if (info.st_uid not in (0, os.geteuid()) or
                (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)):
            raise PermissionError(f"Unsafe parent for private browser pages: {path}")


def _posix_mkdir(parent, name):
    parent = parent.resolve(strict=True)
    _check_posix_parent(parent)
    directory = parent / name
    directory.mkdir(mode=0o700)
    return directory


def _tls_parent():
    home = Path.home().resolve(strict=True)
    parent = home / ".vtune_lite"
    if os.name == "posix":
        _check_posix_parent(home)
    try:
        if os.name == "nt":
            _windows_private_mkdir(parent)
        else:
            parent.mkdir(mode=0o700)
    except FileExistsError:
        pass  # Validate existing directories, never change their permissions.
    else:
        if os.name == "posix":
            parent.chmod(0o700)
    _check_private_directory(parent)
    return parent


@contextmanager
def private_directory(*, for_tls=False):
    """Keep transient TLS files under ~/.vtune_lite; browser pages remain visible."""
    # A non-hidden directory under home is also visible to typical snap
    # browser home interfaces (unlike /tmp or a hidden ~/.cache directory).
    name = ("tls-" if for_tls else _DIR_PREFIX) + secrets.token_hex(16)
    parent = _tls_parent() if for_tls else Path.home()
    if os.name == "nt":
        directory = parent.resolve(strict=True) / name
        _windows_private_mkdir(directory)
    elif os.name == "posix":
        try:
            directory = _posix_mkdir(parent, name)
        except OSError as error:
            if for_tls:
                raise
            if not isinstance(error, PermissionError) and error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.EROFS):
                raise
            directory = _posix_mkdir(Path(tempfile.gettempdir()), name)
    else:
        raise OSError("Private browser pages are unsupported on this platform")
    try:
        if os.name == "posix":
            directory.chmod(0o700)  # restore owner permissions masked by an arbitrary umask
        else:
            _check_windows_directory(directory)
        yield directory
    finally:
        shutil.rmtree(directory)


def _existing_directory(directory):
    path = Path(directory)
    trusted_parent = (path.parent == Path.home().resolve() or
                      (os.name == "posix" and path.parent == Path(tempfile.gettempdir()).resolve(strict=True)))
    if (not trusted_parent or not path.name.startswith(_DIR_PREFIX)
            or path.resolve(strict=True) != path):
        raise PermissionError("Expected a private browser directory created by the viewer")
    _check_private_directory(path)
    return path


def _check_private_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(path)
    if os.name == "posix":
        _check_posix_parent(path.parent)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise PermissionError("Private page directory must be owned by this user and mode 0700")
    elif os.name == "nt":
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError("Private page directory must not be a reparse point")
        _check_windows_directory(path)
    else:
        raise OSError("Private browser pages are unsupported on this platform")


def _write_page(page, html):
    fd = os.open(page, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        stream.write('<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">' + html)


def _start_browser(directory, url):
    page = directory / "start.html"
    _write_page(page, f'<meta http-equiv="refresh" content="0;url={url}"><a href="{url}">Open trace</a>')
    print(f"If the browser does not open, open {page.as_uri()}", file=sys.stderr, flush=True)
    try:
        webbrowser.open_new_tab(page.as_uri())
    except (OSError, webbrowser.Error):
        pass  # Keep the printed fallback available for the lifetime of the service.


@contextmanager
def open_trace_page(trace_route):
    """Automatically open Perfetto without passing the trace capability on argv."""
    _validate_trace_route(trace_route)
    with private_directory() as directory:
        _start_browser(directory, _PERFETTO + trace_route)
        yield


@contextmanager
def unlock_link(key, port, https=False, trace_path=None, *, directory=None):
    private_route(key)  # validate before interpolating into HTML
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("Invalid metrics port")
    if trace_path is not None:
        _validate_trace_route(trace_path)
    scheme = "https" if https else "http"
    host = "localhost" if https else "127.0.0.1"  # legacy TLS certificates name localhost
    unlock = f"{scheme}://{host}:{port}/_unlock#{key}"
    pages = private_directory() if directory is None else nullcontext(_existing_directory(directory))
    with pages as directory:
        page = directory / "unlock.html"
        _write_page(page, f'<a href="{unlock}">Unlock VTune Lite metrics for this browser</a>')
        prompt = "Manual unlock for another browser" if trace_path else "Open this private link once in your metrics browser"
        print(f"{prompt}: {page.as_uri()}", file=sys.stderr, flush=True)
        if trace_path is not None:
            _start_browser(directory, f"{unlock}:{trace_path}")
        yield
