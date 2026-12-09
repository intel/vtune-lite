# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: MIT
"""Browser access to one launch of a loopback metrics service."""

from contextlib import contextmanager
from pathlib import Path
import secrets
import sys
import tempfile
import re
import webbrowser


def new_key():
    return secrets.token_urlsafe(32)


def private_route(key):
    return "/_vtl/" + key


# Keep the capability in origin-scoped storage, not a localhost cookie (cookies
# would also be sent to unrelated services on other localhost ports).
BRIDGE = """<!doctype html><meta charset=utf-8><meta name=referrer content=no-referrer>
<title>VTune Lite metrics</title><p id=message>Open the private unlock link printed by VTune Lite.</p>
<script>
const slot = 'vtune-lite-metrics';
if (location.pathname === '/_unlock') {
    const [key, trace] = location.hash.slice(1).split(':');
    history.replaceState(null, '', '/_unlock');
    if (/^[A-Za-z0-9_-]{43}$/.test(key)) {
        localStorage.setItem(slot, key);
        document.getElementById('message').textContent =
            'Unlocked. Open the dashboard or a metrics link from your trace in this browser.';
        if (trace && /^\\/[A-Za-z0-9_-]{43}\\/trace\\.(json|pftrace)$/.test(trace)) {
            location.replace('https://ui.perfetto.dev/#!/?url=http://127.0.0.1:9001' + trace);
        }
    }
} else if (location.protocol === 'http:' && location.hostname === 'localhost') {
    // Recorded links use localhost; credentials belong only to the bound IPv4 origin.
    location.replace('http://127.0.0.1:' + location.port + location.pathname + location.search);
} else {
    const key = localStorage.getItem(slot) || '';
    if (/^[A-Za-z0-9_-]{43}$/.test(key)) {
        location.replace('/_vtl/' + key + location.pathname + location.search);
    }
}
</script>"""


@contextmanager
def unlock_link(key, port, https=False, trace_path=None):
    scheme = "https" if https else "http"
    host = "localhost" if https else "127.0.0.1"  # legacy TLS certificates name localhost
    unlock = f"{scheme}://{host}:{port}/_unlock#{key}"
    with tempfile.TemporaryDirectory(prefix="vtune-lite-metrics-") as directory:
        page = Path(directory) / "unlock.html"
        page.write_text(f'<meta name="referrer" content="no-referrer">'
                        f'<a href="{unlock}">'
                        'Unlock VTune Lite metrics for this browser</a>', encoding="utf-8")
        prompt = "Manual unlock for another browser" if trace_path else "Open this private link once in your metrics browser"
        print(f"{prompt}: {page.as_uri()}", file=sys.stderr, flush=True)
        if trace_path is not None:
            if not re.fullmatch(r"/[A-Za-z0-9_-]{43}/trace\.(json|pftrace)", trace_path):
                raise ValueError("Invalid trace route for browser launch")
            # Only the private file URI is passed to the OS/browser launcher.
            # The metrics key stays in the localhost fragment, never in the Perfetto URL.
            start = page.with_name("start.html")
            url = f"{unlock}:{trace_path}"
            start.write_text(f'<meta name="referrer" content="no-referrer">'
                             f'<meta http-equiv="refresh" content="0;url={url}">'
                             f'<a href="{url}">Open trace</a>', encoding="utf-8")
            print(f"If the browser does not open, open {start.as_uri()}", file=sys.stderr, flush=True)
            webbrowser.open_new_tab(start.as_uri())
        yield
