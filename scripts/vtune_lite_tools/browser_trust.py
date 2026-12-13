# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: MIT
"""Read-only diagnostics for Linux localhost metrics certificates."""

import configparser
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys


NSS_INSTALL_HINT = ("Ubuntu/Debian: sudo apt install libnss3-tools; "
                    "Fedora/RHEL: sudo dnf install nss-tools.")


def chromium_db():
    legacy = Path.home() / ".pki/nssdb"
    modern = Path.home() / ".local/share/pki/nssdb"
    return modern if modern.is_dir() and not legacy.is_dir() else legacy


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
    candidates = set()
    for root in (".mozilla/firefox", "snap/firefox/common/.mozilla/firefox",
                 ".var/app/org.mozilla.firefox/.mozilla/firefox"):
        base = Path.home() / root
        profiles = configparser.ConfigParser(interpolation=None)
        profiles.read(base / "profiles.ini", encoding="utf-8")
        defaults = [profiles[s]["Default"] for s in profiles.sections()
                    if s.startswith("Install") and profiles.get(s, "Default", fallback="")]
        if not defaults:
            defaults = [profiles[s]["Path"] for s in profiles.sections() if s.startswith("Profile")
                        and profiles.get(s, "Default", fallback="") == "1" and "Path" in profiles[s]]
        candidates.update(base / path for path in defaults)
    return "Firefox", candidates.pop() if len(candidates) == 1 else None


def _trust_hint(cert):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.x509.oid import ExtendedKeyUsageOID

    leaf = x509.load_pem_x509_certificate(cert.read_bytes())
    now = datetime.now(timezone.utc)
    if now < leaf.not_valid_before_utc or now >= leaf.not_valid_after_utc:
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
    tool = shutil.which("certutil")
    if not tool:
        return f"Cannot check {browser} certificate trust: certutil is not on PATH. {NSS_INSTALL_HINT} Then relaunch the viewer."
    if db is None or not (db / "cert9.db").is_file():
        return f"Cannot identify an initialized default {browser} NSS profile. Check trust for {cert} in the profile you use."
    args = [tool, "-L", "-d", f"sql:{db}"]
    def read(extra):
        return subprocess.check_output(args + extra, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       timeout=3, env={**os.environ, "LC_ALL": "C"}).decode(errors="replace")
    der = leaf.public_bytes(serialization.Encoding.DER)
    digest = hashlib.sha256(der).digest()
    nickname = "VTune Lite localhost " + digest.hex()[:12]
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
    command = shlex.join(["certutil", "-A", "-d", f"sql:{db}", "-n", nickname, "-t", "P,,", "-i", str(cert)])
    return (f"No explicit trust for this localhost leaf was confirmed in the default {browser} database ({db}). "
            f"If this is your profile and you want to trust this certificate, close the browser and run as your user:\n  {command}")


def report_browser_trust(cert):
    try:
        hint = _trust_hint(Path(cert))
    except Exception as error:
        # Optional diagnostics must not stop a working TLS service.
        hint = f"Could not verify localhost certificate trust: {error}"
    if hint:
        print(hint, file=sys.stderr)
