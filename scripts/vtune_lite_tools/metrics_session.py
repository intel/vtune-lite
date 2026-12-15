# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: MIT
"""Authorize the browser launched from the owner's one-use private start page."""

from contextlib import contextmanager, nullcontext
from http.cookies import SimpleCookie, CookieError
import secrets

from vtune_lite_tools import metrics_access as access


PAGE = """<!doctype html><meta charset=utf-8><meta name=referrer content=no-referrer>
<title>VTune Lite metrics</title><p>Open the trace in the browser profile launched by VTune Lite.</p>
<script>
(async () => {
  const slot = 'vtune-lite-session-path';
  if (location.pathname === '/_session') {
    const [nonce, route] = location.hash.slice(1).split(':');
    history.replaceState(null, '', '/_session');
    if (!/^[\\w-]{43}$/.test(nonce || '')) return;
    const r = await fetch('/_session', {method:'POST', headers:{'X-VTune-Start':nonce},
                                        mode:'same-origin', redirect:'error', cache:'no-store'});
    if (!r.ok) return;
    const prefix = await r.text();
    localStorage.setItem(slot, prefix);
    if (/^\\/[\\w-]{43}\\/trace\\.(json|pftrace)$/.test(route || '')) {
      location.replace('https://ui.perfetto.dev/#!/?url=http://127.0.0.1:9001'+route);
    } else if (route === 'dashboard') {
      location.replace(prefix+'/perfdashboard');
    } else {
      document.querySelector('p').textContent = 'Metrics access is enabled for this browser.';
    }
  } else {
    const prefix = localStorage.getItem(slot) || '';
    if (/^\\/_vtl\\/[\\w-]{43}$/.test(prefix) && !location.pathname.startsWith('/_vtl/')) {
      location.replace(prefix+location.pathname+location.search);
    }
  }
})().catch(() => {
  document.querySelector('p').textContent =
    'Could not authorize this browser. Allow cookies and site storage for localhost, then restart the viewer.';
});
</script>"""


class Session:
    def __init__(self, port):
        self.origin = f"https://localhost:{port}"
        # Localhost cookies aren't port-scoped. Require both the cookie and an
        # unpredictable path delivered to storage on the exact HTTPS origin.
        self.prefix = "/_vtl/" + access.new_key()
        self.nonce = access.new_key()
        self.cookie = access.new_key()

    def redeem(self, nonce, origin):
        if not self.nonce or origin != self.origin or not secrets.compare_digest(
                nonce.encode(), self.nonce.encode()):
            return None
        self.nonce = None
        return f"vtl_session={self.cookie}; Path={self.prefix}/; Secure; HttpOnly; SameSite=Lax"

    def allowed(self, path, cookie):
        if not path.startswith(self.prefix + "/"):
            return False
        jar = SimpleCookie()
        try:
            jar.load(cookie)
        except CookieError:
            return False
        item = jar.get("vtl_session")
        return item is not None and secrets.compare_digest(item.value.encode(), self.cookie.encode())

    @contextmanager
    def launch(self, route, directory=None, *, dashboard=False):
        if route:
            access._validate_trace_route(route)
        pages = access.private_directory() if directory is None else nullcontext(access._existing_directory(directory))
        with pages as private:
            destination = route or ("dashboard" if dashboard else "")
            url = self.origin + "/_session#" + self.nonce + ":" + destination
            access._start_browser(private, url)
            yield
