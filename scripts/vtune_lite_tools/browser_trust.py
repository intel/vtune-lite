# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: MIT
"""Read-only diagnostics for Linux localhost metrics certificates."""

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys


def certificate_validity(leaf):
    """Return (not before, not after) of leaf in UTC, or None when the dates are not checked.

    cryptography 42 added the timezone-aware attributes; 41 has only the naive
    ones, which are UTC. Older releases are not supported for this check.
    """
    import cryptography
    major = int(cryptography.__version__.split(".")[0])
    if major >= 42:
        return leaf.not_valid_before_utc, leaf.not_valid_after_utc
    if major == 41:
        return (leaf.not_valid_before.replace(tzinfo=timezone.utc),
                leaf.not_valid_after.replace(tzinfo=timezone.utc))
    return None


def nss_install_hint():
    try:
        distro = platform.freedesktop_os_release()
    except OSError:
        distro = {}
    family = (distro.get("ID", "") + " " + distro.get("ID_LIKE", "")).lower().split()
    if {"debian", "ubuntu"}.intersection(family):
        return "  sudo apt install libnss3-tools"
    if {"rhel", "fedora", "centos"}.intersection(family):
        return "  sudo dnf install nss-tools"
    return "  Ubuntu/Debian: sudo apt install libnss3-tools\n  Fedora/RHEL: sudo dnf install nss-tools"


def chromium_db():
    legacy = Path.home() / ".pki/nssdb"
    modern = Path.home() / ".local/share/pki/nssdb"
    return modern if modern.is_dir() and not legacy.is_dir() else legacy


def native_chromium_trust(database, der, nickname=None):
    cmd = [sys.executable, "-I", "-S", str(Path(__file__).with_name("_linux_nss.py")), str(database)]
    if nickname:
        cmd.append(nickname)
    result = subprocess.run(cmd, input=der, capture_output=True, timeout=10)
    if result.returncode == 2 and not nickname:
        return False
    if result.returncode:
        raise OSError(result.stderr.decode(errors="replace").strip() or f"NSS helper exited {result.returncode}")
    return True


def _browser_db():
    browser = os.environ.get("BROWSER")
    if not browser:
        try:
            browser = subprocess.check_output(["xdg-settings", "get", "default-web-browser"],
                                              stderr=subprocess.DEVNULL, text=True, timeout=2)
        except (OSError, subprocess.SubprocessError):
            return "selected browser", None
    browser = browser.lower().strip()
    if "firefox" not in browser and any(name in browser for name in ("chromium", "chrome")):
        return "Chromium", chromium_db()
    if "firefox" not in browser:
        return "selected browser", None
    return "Firefox", None


def _trust_hint(cert):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.x509.oid import ExtendedKeyUsageOID

    leaf = x509.load_pem_x509_certificate(cert.read_bytes())
    now = datetime.now(timezone.utc)
    validity = certificate_validity(leaf)
    if validity and not validity[0] <= now < validity[1]:
        return f"{cert} is expired or not yet valid. Check the system clock and renew or replace the certificate."
    try:
        names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if "localhost" not in [s.lower() for s in names.get_values_for_type(x509.DNSName)]:
            return f"{cert} does not cover localhost. Replace it with a localhost server certificate."
    except x509.ExtensionNotFound:
        return f"{cert} has no localhost subject alternative name. Replace it with a localhost server certificate."
    if leaf.subject != leaf.issuer:
        return None  # Issuer trust may come from browser or enterprise roots, not a local leaf entry.
    leaf.verify_directly_issued_by(leaf)
    local_names = all((isinstance(name, x509.DNSName) and name.value.lower() == "localhost") or
                      (isinstance(name, x509.IPAddress) and getattr(name.value, "is_loopback", False))
                      for name in names)
    if (not local_names or leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca or
            ExtendedKeyUsageOID.SERVER_AUTH not in leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value):
        return f"{cert} is not a dedicated localhost server leaf; not suggesting a trust import."
    browser, db = _browser_db()
    if browser == "Firefox":
        fingerprint = hashlib.sha256(leaf.public_bytes(serialization.Encoding.DER)).digest().hex(":").upper()
        return ("Firefox may not trust this self-signed localhost certificate. Open the metrics link as usual. "
                "If it opens, no action is needed.\n"
                "If Firefox offers a site exception for localhost:8000, view the certificate first. "
                "Only accept if its SHA-256 fingerprint matches:\n"
                f"  {fingerprint}\n"
                "If no exception is offered, use Chrome/Chromium or supply a Firefox-trusted localhost "
                "certificate and matching key with --certificate and --key.")
    tool = shutil.which("certutil")
    missing = (f"The viewer can continue, but could not check whether {browser} trusts the localhost certificate "
               "(certutil not found).\nIf the metrics link opens without a certificate warning, no action is needed.\n"
               f"If you see a certificate warning, install the browser trust tool:\n{nss_install_hint()}") if not tool else ""
    if db is None or not (db / "cert9.db").is_file():
        return (missing + "\n" if missing else "") + f"Check trust for {cert} in the profile you use; no default {browser} database was identified."
    der = leaf.public_bytes(serialization.Encoding.DER)
    digest = hashlib.sha256(der).digest()
    nickname = "VTune Lite localhost " + digest.hex()[:12]
    command = shlex.join(["certutil", "-A", "-d", f"sql:{db}", "-n", nickname, "-t", "P,,", "-i", str(cert)])
    action = (f"To trust this certificate in your default {browser} profile, close {browser}, run as your normal user "
              f"(no sudo), then reopen {browser} and retry the metrics link:\n  {command}")
    if not tool:
        if browser == "Chromium":
            try:
                if native_chromium_trust(db, der):
                    return None
            except (OSError, subprocess.SubprocessError) as error:
                missing += f"\nThe libnss3 check also failed: {error}"
            else:
                missing = (f"No explicit trust for this localhost certificate was confirmed in {db}.\n"
                           f"For manual registration install certutil:\n{nss_install_hint()}")
        return missing + "\nInstalling the tool alone does not grant trust.\n" + action
    args = [tool, "-L", "-d", f"sql:{db}"]
    def read(extra):
        return subprocess.check_output(args + extra, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       timeout=3, env={**os.environ, "LC_ALL": "C"}).decode(errors="replace")
    for entry in read([]).splitlines():
        fields = entry.rsplit(None, 1)
        if len(fields) != 2 or "P" not in fields[1].split(",")[0] or fields[1].count(",") != 2:
            continue
        # NSS may return multiple same-subject certificates for one nickname.
        for record in re.split("^Certificate:$", read(["-n", fields[0].strip()]), flags=re.M):
            fingerprint = re.search(r"Fingerprint \(SHA-256\):\s+([0-9A-Fa-f:]+)", record)
            flags = re.search(r"SSL Flags:(.*?)Email Flags:", record, re.S)
            if (fingerprint and fingerprint[1].lower() == digest.hex(":") and flags
                    and "Trusted" in flags[1].split()):
                return None
    return f"No explicit trust for this localhost certificate was confirmed in {db}.\n{action}"


def print_trust_warning(hint):
    lines = ("WARNING: " + hint).split("\n")
    if sys.stderr.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb":
        lines[0] = f"\033[1;33m{lines[0]}\033[0m"
        for i, line in enumerate(lines[1:], 1):
            if line.startswith("  "):
                lines[i] = f"\033[1;36m{line}\033[0m"
    print("\n".join(lines), file=sys.stderr)


def report_browser_trust(cert):
    try:
        hint = _trust_hint(Path(cert))
    except Exception as error:
        # Optional diagnostics must not stop a working TLS service.
        hint = f"Could not verify localhost certificate trust: {error}"
    if hint:
        print_trust_warning(hint)
