import contextlib
import asyncio
import http.client
import io
import ipaddress
import os
import re
import stat
import socket
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
import warnings
from http.cookies import SimpleCookie
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit
from urllib.request import url2pathname

from bokeh.models import Div
from bokeh.util.warnings import BokehUserWarning
from tornado.ioloop import IOLoop
from tornado.httpclient import HTTPClientError, HTTPRequest
from tornado.websocket import websocket_connect
from bokeh.util.token import generate_jwt_token, generate_session_id

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from vtune_lite_tools import perfdashboard
from vtune_lite_tools import perfmetrics as analyzeperfmetrics
from vtune_lite_tools import browser_trust, metrics_session
from vtune_lite_tools.browser_trust import certificate_validity
from vtune_lite_tools.metrics_redirect import metrics_redirect
from vtune_lite_tools.perfdashboard import (check_port_available, create_server, prewarm_session,
                           start_server_process, stop_owned_process)


class CertificateRegistrationTest(unittest.TestCase):
    def test_only_exact_generated_leaf_retries_failed_import(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, "home", return_value=Path(home)), \
                patch.object(analyzeperfmetrics, "_register_generated_certificate", side_effect=[False, True]) as trust:
            with analyzeperfmetrics.metrics_certificate() as pair:
                cert, key = map(Path, pair)
                original = cert.read_bytes()
            with analyzeperfmetrics.metrics_certificate(*pair):
                self.assertEqual(trust.call_count, 1)
            analyzeperfmetrics.GenerateSelfSignedCertificate(cert, key, reuse_key=True)
            with analyzeperfmetrics.metrics_certificate():
                self.assertEqual(trust.call_count, 1)
            cert.write_bytes(original)
            with analyzeperfmetrics.metrics_certificate():
                self.assertEqual(trust.call_count, 2)
                trust.assert_called_with(cert)
            with analyzeperfmetrics.metrics_certificate():
                self.assertEqual(trust.call_count, 2)

    def test_expired_leaf_replaced_before_registration_succeeds(self):
        from datetime import timedelta
        from cryptography import x509
        with tempfile.TemporaryDirectory() as home, patch.object(Path, "home", return_value=Path(home)), \
                patch.object(analyzeperfmetrics, "_register_generated_certificate", side_effect=[True, False, True]) as trust:
            with analyzeperfmetrics.metrics_certificate() as pair:
                cert, key = map(Path, pair)
                original_key = key.read_bytes()
                expiry = certificate_validity(x509.load_pem_x509_certificate(cert.read_bytes()))[1]
            with patch.object(analyzeperfmetrics, "_utc_now", return_value=expiry + timedelta(days=1)):
                with analyzeperfmetrics.metrics_certificate():
                    renewed = cert.read_bytes()
                    leaf = x509.load_pem_x509_certificate(renewed)
                    self.assertLessEqual(certificate_validity(leaf)[0], analyzeperfmetrics._utc_now())
                    self.assertGreater(certificate_validity(leaf)[1], analyzeperfmetrics._utc_now())
                    self.assertEqual(key.read_bytes(), original_key)
                    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(*pair)
                with analyzeperfmetrics.metrics_certificate():
                    trust.assert_called_with(cert)
                    self.assertEqual(trust.call_count, 3)
                    self.assertEqual(cert.read_bytes(), renewed)
                with analyzeperfmetrics.metrics_certificate():
                    self.assertEqual(trust.call_count, 3)

    def test_expiry_is_read_with_cryptography_41_and_not_checked_before_it(self):
        from datetime import timedelta
        import cryptography
        from cryptography import x509
        with tempfile.TemporaryDirectory() as home, patch.object(Path, "home", return_value=Path(home)), \
                patch.object(analyzeperfmetrics, "_register_generated_certificate", return_value=True) as trust:
            with analyzeperfmetrics.metrics_certificate() as pair:
                cert = Path(pair[0])
                original = cert.read_bytes()
                expiry = certificate_validity(x509.load_pem_x509_certificate(original))[1]
            self.assertEqual(expiry.utcoffset(), timedelta(0))
            with patch.object(analyzeperfmetrics, "_utc_now", return_value=expiry + timedelta(days=1)), \
                    warnings.catch_warnings():
                warnings.simplefilter("ignore")  # newer releases deprecate the attributes 41 has
                with patch.object(cryptography, "__version__", "40.0.2"), \
                        contextlib.redirect_stderr(io.StringIO()) as notice, \
                        analyzeperfmetrics.metrics_certificate():
                    self.assertEqual(cert.read_bytes(), original)
                    self.assertIn("Not checking the expiry", notice.getvalue())
                with patch.object(cryptography, "__version__", "41.0.7"), \
                        analyzeperfmetrics.metrics_certificate():
                    self.assertNotEqual(cert.read_bytes(), original)
            self.assertEqual(trust.call_count, 2)

    def test_enrollment_rejects_missing_extensions_and_invalid_signature(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from vtune_lite_tools.metrics_access import tls_directory
        with tempfile.TemporaryDirectory() as home, patch.object(Path, "home", return_value=Path(home)), \
                patch.object(analyzeperfmetrics, "_register_generated_certificate") as trust:
            parent = tls_directory()
            cert, key = parent / "localhost.crt", parent / "localhost.key"
            analyzeperfmetrics.GenerateSelfSignedCertificate(cert, key)
            if os.name == "posix":
                key.chmod(0o600)
            leaf = x509.load_pem_x509_certificate(cert.read_bytes())
            der = leaf.public_bytes(serialization.Encoding.DER)
            broken = ssl.DER_cert_to_PEM_cert(der[:-1] + bytes([der[-1] ^ 1])).encode("ascii")
            private = serialization.load_pem_private_key(key.read_bytes(), password=None)
            no_extensions = (x509.CertificateBuilder().subject_name(leaf.subject).issuer_name(leaf.issuer)
                             .public_key(leaf.public_key()).serial_number(leaf.serial_number)
                             .not_valid_before(certificate_validity(leaf)[0]).not_valid_after(certificate_validity(leaf)[1])
                             .sign(private, hashes.SHA256()).public_bytes(serialization.Encoding.PEM))
            for pem in (broken, no_extensions):
                cert.write_bytes(pem)
                with self.assertRaisesRegex(ValueError, "self-signed localhost"), \
                        analyzeperfmetrics.metrics_certificate(enroll=True):
                    self.fail("enrolled invalid certificate")
                self.assertFalse(list(parent.glob("renew-*")))
            trust.assert_not_called()
            with patch.dict(sys.modules, {"cryptography": None}), \
                    self.assertRaisesRegex(ImportError, "install.*--certificate"), \
                    analyzeperfmetrics.metrics_certificate(enroll=True):
                self.fail("enrolled without cryptography")

    def test_publish_without_hardlinks_does_not_overwrite_existing_file(self):
        with tempfile.TemporaryDirectory() as home, patch.object(os, "link", side_effect=OSError("no hard links")):
            source, existing = Path(home) / "key", Path(home) / "backup"
            source.write_bytes(b"key data")
            existing.write_bytes(b"older backup")
            with self.assertRaises(FileExistsError):
                analyzeperfmetrics._move_tls_file_exclusive(source, existing)
            self.assertEqual(source.read_bytes(), b"key data")
            self.assertEqual(existing.read_bytes(), b"older backup")

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_restrictive_umask_allows_second_https_launch(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, "home", return_value=Path(home)), \
                patch.object(analyzeperfmetrics, "_register_generated_certificate", return_value=True) as trust:
            mask = os.umask(0o777)
            try:
                for _ in range(2):
                    with analyzeperfmetrics.metrics_certificate() as pair:
                        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(*pair)
            finally:
                os.umask(mask)
            trust.assert_called_once()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux NSS")
    def test_chromium_leaf_without_certutil(self):
        import ctypes
        try:
            ctypes.CDLL("libnss3.so")
        except OSError:
            self.skipTest("libnss3 not installed")
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch.object(shutil, "which", return_value=None), patch.dict(os.environ, BROWSER="google-chrome"):
            cert, key = Path(tmp) / "localhost.crt", Path(tmp) / "localhost.key"
            analyzeperfmetrics.GenerateSelfSignedCertificate(cert, key)
            self.assertTrue(analyzeperfmetrics._register_generated_certificate(cert))
            self.assertIsNone(browser_trust._trust_hint(cert))
            analyzeperfmetrics.GenerateSelfSignedCertificate(cert, key)
            self.assertIn("No explicit trust", browser_trust._trust_hint(cert))
            self.assertFalse(browser_trust.native_chromium_trust(
                browser_trust.chromium_db(), ssl.PEM_cert_to_DER_cert(cert.read_text())))

    def test_expired_leaf_does_not_suggest_changing_trust(self):
        from datetime import datetime, timedelta, timezone
        with tempfile.TemporaryDirectory() as tmp:
            cert = Path(tmp) / "localhost.crt"
            with patch.object(analyzeperfmetrics, "_utc_now",
                              return_value=datetime.now(timezone.utc) - timedelta(days=370)):
                analyzeperfmetrics.GenerateSelfSignedCertificate(cert, Path(tmp) / "key")
            with patch.object(browser_trust, "_browser_db") as lookup:
                self.assertIn("renew or replace", browser_trust._trust_hint(cert))
                lookup.assert_not_called()

    def test_firefox_guidance_identifies_leaf_without_nss_tools(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch.dict(os.environ, BROWSER="firefox"), patch.object(shutil, "which") as lookup:
            cert = Path(tmp) / "localhost.crt"
            analyzeperfmetrics.GenerateSelfSignedCertificate(cert, Path(tmp) / "key")
            hint = browser_trust._trust_hint(cert)
            lookup.assert_not_called()
            der = ssl.PEM_cert_to_DER_cert(cert.read_text())
            self.assertIn(hashlib.sha256(der).digest().hex(":").upper(), hint)
            self.assertIn("localhost:8000", hint)
            self.assertNotIn("certutil", hint)

    def test_old_pair_requires_enrollment_then_renews_only_after_trust(self):
        from datetime import timedelta
        from cryptography import x509
        from vtune_lite_tools.metrics_access import tls_directory
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch.object(analyzeperfmetrics, "_register_generated_certificate") as register:
            parent = tls_directory()
            cert, key = parent / "localhost.crt", parent / "localhost.key"
            analyzeperfmetrics.GenerateSelfSignedCertificate(cert, key)
            if os.name == "posix":
                key.chmod(0o600)
            original = cert.read_bytes()
            expiration = certificate_validity(x509.load_pem_x509_certificate(original))[1]
            with patch.object(analyzeperfmetrics, "_utc_now", return_value=expiration), \
                    analyzeperfmetrics.metrics_certificate():
                register.assert_not_called()
            with analyzeperfmetrics.metrics_certificate(enroll=True):
                register.assert_not_called()
            with patch.object(analyzeperfmetrics, "_utc_now", return_value=expiration - timedelta(days=30, seconds=1)), \
                    analyzeperfmetrics.metrics_certificate():
                register.assert_not_called()
            register.return_value = False
            with patch.object(analyzeperfmetrics, "_utc_now", return_value=expiration - timedelta(days=30)), \
                    analyzeperfmetrics.metrics_certificate():
                register.assert_called_once()
                self.assertEqual(cert.read_bytes(), original)
            register.return_value = True
            with patch.object(analyzeperfmetrics, "_utc_now", return_value=expiration + timedelta(days=1)), \
                    analyzeperfmetrics.metrics_certificate():
                self.assertEqual(register.call_count, 2)
                renewed = x509.load_pem_x509_certificate(cert.read_bytes())
                self.assertGreater(certificate_validity(renewed)[1], expiration)
                self.assertNotEqual(cert.read_bytes(), original)
                ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
            with analyzeperfmetrics.metrics_certificate():
                self.assertEqual(register.call_count, 2)

    def test_windows_import_uses_only_public_leaf_and_current_user(self):
        cert = Path("localhost.crt")
        with patch.object(sys, "platform", "win32"), patch.dict(os.environ, SystemRoot="Windows"), \
                patch.object(subprocess, "run") as run:
            analyzeperfmetrics._register_generated_certificate(cert)
        run.assert_called_once_with([Path("Windows/System32/certutil.exe"), "-user", "-addstore",
                                     "Root", cert], check=True)

    def test_mac_import_is_scoped_to_ssl_localhost_and_login_keychain(self):
        cert = Path("localhost.crt")
        with patch.object(sys, "platform", "darwin"), patch.object(subprocess, "check_output",
                return_value='  "/user/login.keychain-db"\n'), patch.object(subprocess, "run") as run:
            analyzeperfmetrics._register_generated_certificate(cert)
        run.assert_called_once_with(["/usr/bin/security", "add-trusted-cert", "-r", "trustRoot",
                                     "-p", "ssl", "-s", "localhost", "-k", "/user/login.keychain-db", cert], check=True)


class BridgeTest(unittest.TestCase):
    @staticmethod
    def ephemeral_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    @staticmethod
    def request(port, tls, path, *, method="GET", headers=None):
        with contextlib.closing(http.client.HTTPSConnection("localhost", port, context=tls, timeout=10)) as client:
            client.request(method, path, headers=headers or {})
            response = client.getresponse()
            return response.status, response.headers, response.read()

    def authorize(self, port, tls, origin, nonce):
        def redeem(origin):
            return self.request(port, tls, "/_session", method="POST",
                                headers={"Origin": origin, "X-VTune-Start": nonce})

        status, headers, _ = redeem("https://other.invalid")
        self.assertEqual(status, 403)
        self.assertNotIn("Set-Cookie", headers)
        status, headers, body = redeem(origin)
        self.assertEqual(status, 200)
        prefix = body.decode()
        cookie = SimpleCookie(headers["Set-Cookie"])["vtl_session"]
        self.assertEqual(cookie["path"], prefix + "/")
        self.assertTrue(cookie["secure"])
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"].lower(), "lax")
        status, headers, _ = redeem(origin)
        self.assertEqual(status, 403)
        self.assertNotIn("Set-Cookie", headers)
        return prefix, {"Cookie": f"{cookie.key}={cookie.value}"}

    def launch_nonce(self, page_uri, origin, destination=""):
        source = urlsplit(page_uri)
        self.assertEqual(source.scheme, "file")
        page = Path(url2pathname(source.path)).read_text(encoding="utf-8")
        match = re.search(r'href="' + re.escape(origin) + r'/_session#([\w-]+):' + re.escape(destination) + '"', page)
        self.assertIsNotNone(match, "expected a private session start link")
        return match[1]

    def test_pdf_bounds_handshake_before_wrapping_client(self):
        server = object.__new__(analyzeperfmetrics._MetricsPDFServer)
        client = MagicMock()
        def handshake(connection, *, server_side):
            connection.settimeout.assert_called_once_with(5)
            self.assertTrue(server_side)
            raise TimeoutError("handshake deadline")
        server.tls_context = MagicMock()
        server.tls_context.wrap_socket.side_effect = handshake
        with patch.object(analyzeperfmetrics.HTTPServer, "get_request", return_value=(client, ("127.0.0.1", 1))):
            with self.assertRaises(TimeoutError):
                server.get_request()
        client.close.assert_called_once()

    def test_redirect_keeps_ipv4_when_ipv6_unavailable(self):
        import errno
        start = asyncio.start_server
        async def ipv4_only(callback, host, port, **kwargs):
            if host == "::1":
                raise OSError(errno.EADDRNOTAVAIL, "IPv6 unavailable")
            return await start(callback, host, port, **kwargs)
        with patch.object(asyncio, "start_server", ipv4_only), patch.object(socket, "has_ipv6", True), \
                metrics_redirect(0, 0) as port, contextlib.closing(http.client.HTTPConnection(
                    "127.0.0.1", port, timeout=5)) as client:
            client.request("GET", "/kernel/1")
            self.assertEqual(client.getresponse().getheader("Location"), f"https://localhost:{port}/kernel/1")

    def test_redirect_stops_while_a_connection_is_open(self):
        with socket.create_server(("127.0.0.1", 0)) as backend:
            closed = threading.Event()

            def leave():
                with metrics_redirect(backend.getsockname()[1], 0) as port:
                    client = socket.create_connection(("127.0.0.1", port), timeout=5)
                    self.addCleanup(client.close)
                    client.sendall(b"\x16")
                    upstream, _ = backend.accept()
                    self.addCleanup(upstream.close)
                    self.assertEqual(upstream.recv(1), b"\x16")
                closed.set()

            thread = threading.Thread(target=leave, daemon=True)
            thread.start()
            self.assertTrue(closed.wait(10), "the redirect did not stop with a connection open")

    def setUp(self):
        if sys.platform in ("win32", "darwin"):
            registration = patch.object(analyzeperfmetrics, "_register_generated_certificate")
            registration.start()
            self.addCleanup(registration.stop)

    def test_dashboard_listener_is_loopback_only(self):
        args = SimpleNamespace(input="metrics.csv", trace=None, eustall=True)
        addresses = []
        original_bind = socket.socket.bind

        def record_bind(sock, address):
            original_bind(sock, address)
            addresses.append(sock.getsockname()[0])

        loop = IOLoop()
        server = None
        try:
            with patch.object(socket.socket, "bind", record_bind):
                server = create_server(args, loop, port=0, session=metrics_session.Session(0))
            self.assertTrue(addresses, "server did not bind any sockets")
            self.assertTrue(all(ipaddress.ip_address(a).is_loopback for a in addresses), addresses)
        finally:
            if server is not None:
                server.stop()
            loop.close(all_fds=True)

    def run_pdf_probe(self, redirect, probe):
        public_port = None

        @contextlib.contextmanager
        def ephemeral_redirect(backend, port):
            nonlocal public_port
            with metrics_redirect(backend, 0) as public_port:
                yield

        class ProbeServer(analyzeperfmetrics._MetricsPDFServer):
            def __init__(self, address, handler):
                super().__init__((address[0], 0), handler)

            def serve_forever(server):
                self.assertTrue(ipaddress.ip_address(server.socket.getsockname()[0]).is_loopback)
                launch.assert_called_once()
                nonce = self.launch_nonce(launch.call_args.args[0], "https://localhost:8000")
                cert = Path.home() / ".vtune_lite/localhost.crt"
                worker = threading.Thread(target=super().serve_forever)
                worker.start()
                try:
                    probe(public_port or server.server_port, server.server_port, cert, nonce)
                finally:
                    server.shutdown()
                    worker.join(timeout=5)

        metrics = MagicMock(is_eustall=False)
        metrics.get_device.return_value.get_device_data.return_value.shape = (1, 1)
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch("webbrowser.open_new_tab") as launch, \
                patch("vtune_lite_tools.metrics_redirect.metrics_redirect", ephemeral_redirect), \
                patch.object(analyzeperfmetrics, "_MetricsPDFServer", ProbeServer), patch.object(
            analyzeperfmetrics, "HttpAnalyzePerfMetrics",
                        return_value=(None, io.BytesIO(b"test report"))) as render:
            mode = "--http" if redirect else "--https"
            analyzeperfmetrics.PerfMetricsHTTPServer(analyzeperfmetrics.ParseArguments([mode, "metrics.csv"]), metrics)
        render.assert_called_once()

    def test_metrics_listener_is_loopback_only(self):
        def probe(public, backend, cert, nonce):
            path = "/host/0/7/3/9"
            with contextlib.closing(http.client.HTTPConnection("localhost", public, timeout=5)) as client:
                client.request("GET", path)
                response = client.getresponse()
                self.assertEqual((response.status, response.getheader("Location"), response.read()),
                                 (307, f"https://localhost:{public}{path}", b""))
            tls = ssl.create_default_context(cafile=cert)
            prefix, profile = self.authorize(public, tls, "https://localhost:8000", nonce)
            for port in (public, backend):
                for target, headers in ((path, {}), (prefix + path, {}), (path, profile)):
                    self.assertEqual(self.request(port, tls, target, headers=headers)[0], 403)
            status, _, body = self.request(public, tls, prefix + path, headers=profile)
            self.assertEqual((status, body), (200, b"test report"))

        self.run_pdf_probe(True, probe)

    def test_https_serves_direct_kernel_link(self):
        def probe(port, backend, cert, nonce):
            self.assertEqual(port, backend)
            legacy = ssl.create_default_context(cafile=cert)
            legacy.maximum_version = ssl.TLSVersion.TLSv1_2
            with self.assertRaises(ssl.SSLError):
                self.request(port, legacy, "/_session")
            tls = ssl.create_default_context(cafile=cert)
            prefix, profile = self.authorize(port, tls, "https://localhost:8000", nonce)
            status, headers, body = self.request(port, tls, prefix + "/host/0/7/3/9", headers=profile)
            self.assertEqual((status, headers["Referrer-Policy"], body), (200, "no-referrer", b"test report"))

        self.run_pdf_probe(False, probe)

    def test_duplicate_reference_warning_filter(self):
        args = SimpleNamespace(input="metrics.csv", trace=None, eustall=True)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with patch("vtune_lite_tools.perfdashboard.Server"), patch("vtune_lite_tools.perfdashboard.ScriptHandler"):
                create_server(args, port=0, session=metrics_session.Session(0))
            for reference in ("p1358", "p1540", "p1722"):
                warnings.warn(f"reference already known '{reference}'", BokehUserWarning)
            warnings.warn("Other Bokeh warning", BokehUserWarning)
            warnings.warn("reference already known 'p1358'", UserWarning)
        self.assertEqual([str(item.message) for item in caught], [
            "Other Bokeh warning", "reference already known 'p1358'",
        ])

    @unittest.skipUnless(os.name == "posix", "POSIX key permissions")
    def test_generated_tls_key_is_private_and_never_falls_back_to_tmp(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, "home", return_value=Path(home)):
            previous = os.umask(0)
            try:
                with analyzeperfmetrics.metrics_certificate() as (cert, key):
                    key = Path(key)
                    self.assertEqual(key, Path(home).resolve() / ".vtune_lite" / "localhost.key")
                    self.assertEqual(stat.S_IMODE(key.parent.stat().st_mode), 0o700)
                    self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
                    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
                original = Path(cert).read_bytes()
                with patch.object(analyzeperfmetrics, "GenerateSelfSignedCertificate") as generate, \
                        analyzeperfmetrics.metrics_certificate() as reused:
                    generate.assert_not_called()
                    self.assertEqual(reused, (cert, str(key)))
                    self.assertEqual(Path(cert).read_bytes(), original)
                    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(*reused)
            finally:
                os.umask(previous)
            (Path(home) / ".vtune_lite").chmod(0o755)
            with self.assertRaisesRegex(PermissionError, r"\.vtune_lite.*chmod 700"), analyzeperfmetrics.metrics_certificate():
                self.fail("used an insecure existing TLS parent")
            with patch.object(Path, "home", return_value=Path(home) / "missing"), \
                    patch.object(analyzeperfmetrics, "GenerateSelfSignedCertificate") as generate:
                with self.assertRaises(OSError), analyzeperfmetrics.metrics_certificate():
                    self.fail("TLS key generated outside the user home")
                generate.assert_not_called()

    def test_incomplete_default_pair_is_preserved_and_replaced(self):
        from cryptography import x509
        for missing in ("localhost.crt", "localhost.key"):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(Path, "home", return_value=Path(tmp)), \
                    patch.object(os, "link", side_effect=OSError("filesystem does not support hard links")), \
                    patch.object(analyzeperfmetrics, "_register_generated_certificate", return_value=True) as register:
                with analyzeperfmetrics.metrics_certificate() as pair:
                    cert, key = map(Path, pair)
                    original = x509.load_pem_x509_certificate(cert.read_bytes()).public_key()
                survivor = key if missing == cert.name else cert
                original_stat = survivor.stat()
                (cert.parent / missing).unlink()
                with analyzeperfmetrics.metrics_certificate() as repaired:
                    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(*repaired)
                    self.assertNotEqual(original.public_numbers(),
                                        x509.load_pem_x509_certificate(cert.read_bytes()).public_key().public_numbers())
                    backup, = cert.parent.glob(survivor.name + ".*.bak")
                    self.assertTrue(os.path.samestat(original_stat, backup.stat()))
                with analyzeperfmetrics.metrics_certificate():
                    self.assertEqual(register.call_count, 2)

    def test_standalone_dashboard_launches_private_start_page(self):
        port = self.ephemeral_port()
        args = perfdashboard.parse_arguments(["metrics.csv", "--https", "--eustall"])
        loop = IOLoop()
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch("webbrowser.open_new_tab", side_effect=lambda uri: self.launch_nonce(
                    uri, f"https://localhost:{port}", "dashboard")) as launch, \
                patch.object(perfdashboard, "IOLoop", return_value=loop), patch.object(loop, "start"), patch.dict(os.environ):
            for name in ("VTUNE_LITE_PRIVATE_METRICS", "VTUNE_LITE_VIEW_TRACE_ROUTE", "VTUNE_LITE_VIEW_PRIVATE_DIR",
                         "VTUNE_LITE_DASHBOARD_PREWARM"):
                os.environ.pop(name, None)
            perfdashboard.run_server(args, port=port)
        launch.assert_called_once()

    def test_dashboard_direct_https_and_secure_websocket(self):
        args = SimpleNamespace(input="metrics.csv", trace=None, eustall=True)
        loop = IOLoop()
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                analyzeperfmetrics.metrics_certificate() as (cert, tls_key):
            context = ssl.create_default_context(cafile=cert)
            public = self.ephemeral_port()
            session = metrics_session.Session(public)
            server = create_server(args, loop, port=0, certfile=cert, keyfile=tls_key,
                                   public_port=public, session=session)
            server.start()
            worker = threading.Thread(target=loop.start)
            worker.start()
            with contextlib.ExitStack() as stack:
                stack.callback(loop.close, all_fds=True)
                stack.callback(worker.join, 5)
                stack.callback(loop.add_callback, loop.stop)
                stack.callback(loop.add_callback, server.stop)
                stack.enter_context(metrics_redirect(server.port, public))
                legacy = ssl.create_default_context(cafile=cert)
                legacy.maximum_version = ssl.TLSVersion.TLSv1_2
                with self.assertRaises(ssl.SSLError), contextlib.closing(http.client.HTTPSConnection(
                        "localhost", public, context=legacy, timeout=5)) as client:
                    client.connect()
                path = "/host/0/7/3/9?name=a%20b&rank=1"
                for method, target, status in [("GET", path, 307), ("HEAD", path, 307),
                                                ("POST", path, 400), ("GET", "//external.example/", 400)]:
                    with contextlib.closing(http.client.HTTPConnection("localhost", public, timeout=5)) as client:
                        client.request(method, target, headers={"Host": "external.example"})
                        response = client.getresponse()
                        self.assertEqual(response.status, status)
                        self.assertEqual(response.read(), b"")
                        self.assertEqual(response.getheader("Location"),
                                         f"https://localhost:{public}{path}" if status == 307 else None)
                origin = f"https://localhost:{public}"
                prefix, profile = self.authorize(public, context, origin, session.nonce)
                kernel = "/host/0/7/3/9"
                for port in (public, server.port):
                    for target, headers in ((kernel, {}), (prefix + kernel, {}), (kernel, profile), ("/perfdashboard", {}),
                                            (prefix + "/perfdashboard", {})):
                        self.assertEqual(self.request(port, context, target, headers=headers)[0], 403)
                    status, headers, _ = self.request(port, context, prefix + kernel, headers=profile)
                    self.assertEqual((status, headers["Location"]),
                                     (302, prefix + "/perfdashboard?gid=9&pid=7&kernel_id=3"))

                async def connect():
                    protocols = ["bokeh", generate_jwt_token(generate_session_id())]
                    for port in (public, server.port):
                        url = f"wss://localhost:{port}{prefix}/perfdashboard/ws"
                        for headers in ({"Origin": origin}, {**profile, "Origin": "https://other.invalid"}):
                            with self.assertRaises(HTTPClientError) as denied:
                                await websocket_connect(HTTPRequest(url, headers=headers, ssl_options=context,
                                                                    connect_timeout=5), subprotocols=protocols)
                            self.assertEqual(denied.exception.code, 403)
                    request = HTTPRequest(f"wss://localhost:{public}{prefix}/perfdashboard/ws",
                                          headers={**profile, "Origin": origin}, ssl_options=context, connect_timeout=5)
                    ws = await websocket_connect(request, subprotocols=protocols)
                    try:
                        self.assertIn("ACK", await asyncio.wait_for(ws.read_message(), timeout=5))
                    finally:
                        ws.close()
                asyncio.run(connect())

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("certutil"), "Linux NSS certutil required")
    def test_first_https_trusts_only_generated_leaf_and_respects_revocation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)):
            db = ["-d", f"sql:{tmp}/.pki/nssdb"]
            with analyzeperfmetrics.metrics_certificate() as (cert, key):
                entries = subprocess.check_output(["certutil", "-L", *db], text=True)
                entry, = [line for line in entries.splitlines() if line.startswith("VTune Lite localhost ")]
                nickname, flags = entry.rsplit(None, 1)
                self.assertEqual(flags, "P,,")
                stored = subprocess.check_output(["certutil", "-L", *db, "-n", nickname, "-r"])
                self.assertEqual(stored, ssl.PEM_cert_to_DER_cert(Path(cert).read_text()))
                subprocess.run(["certutil", "-D", *db, "-n", nickname], check=True)
            for args in ((), (cert, key)):
                with analyzeperfmetrics.metrics_certificate(*args):
                    self.assertNotIn(nickname, subprocess.check_output(["certutil", "-L", *db], text=True))

    def test_occupied_port_is_not_killed(self):
        with patch("vtune_lite_tools.perfdashboard.socket.create_connection") as connection, patch(
            "vtune_lite_tools.perfdashboard.subprocess.Popen"
        ) as spawn:
            with self.assertRaisesRegex(OSError, "Port 8000 is in use"):
                check_port_available(8000)
            connection.return_value.close.assert_called_once()
            spawn.assert_not_called()

    def test_owned_process_cleanup(self):
        proc = MagicMock()
        proc.poll.return_value = None
        stop_owned_process(proc)
        proc.terminate.assert_called_once()
        proc.wait.assert_called_once_with(timeout=5)
        proc.poll.return_value = 0
        stop_owned_process(proc)
        proc.terminate.assert_called_once()

    def test_prewarm_is_quiet(self):
        output = io.StringIO()
        session = metrics_session.Session(0)
        with patch("http.client.HTTPSConnection") as connection, contextlib.redirect_stdout(output):
            prewarm_session(0, tls_context=ssl.create_default_context(), session=session)
        request = connection.return_value.request.call_args
        method, path = request.args[:2]
        self.assertEqual((method, path), ("GET", session.prefix + "/perfdashboard"))
        self.assertTrue(session.allowed(path, request.kwargs["headers"]["Cookie"]))
        self.assertEqual(output.getvalue(), "")

    def test_server_process_command(self):
        proc = MagicMock(**{"poll.return_value": None})
        output = io.StringIO()
        with patch("vtune_lite_tools.perfdashboard.check_port_available") as check, patch(
            "vtune_lite_tools.perfdashboard.subprocess.Popen", return_value=proc
        ) as spawn, patch("vtune_lite_tools.perfdashboard.socket.create_connection"), patch(
            "vtune_lite_tools.perfdashboard.time.sleep"
        ), patch.object(analyzeperfmetrics, "metrics_certificate", return_value=contextlib.nullcontext(
            ("localhost.crt", "localhost.key"))) as prepare, patch(
            "vtune_lite_tools.perfdashboard.prewarm_session") as prewarm, contextlib.redirect_stdout(output):
            started = start_server_process("metrics.csv", trace="trace.json", eustall=True)
        prepare.assert_called_once_with(None, None)
        self.assertIs(started, proc)
        check.assert_called_once_with(8000)
        prewarm.assert_not_called()
        self.assertEqual(spawn.call_args.kwargs["env"]["VTUNE_LITE_DASHBOARD_PREWARM"], "1")
        command = spawn.call_args[0][0]
        self.assertEqual(command[1], str(Path(perfdashboard.__file__).resolve()))
        self.assertEqual(command[2:], [str(Path("metrics.csv").resolve()),
                                       "--trace", str(Path("trace.json").resolve()), "--eustall",
                                       "--certificate", "localhost.crt", "--key", "localhost.key"])
        self.assertIn("https://localhost:8000/perfdashboard", output.getvalue())

    def test_idle_connection_does_not_block_kernel_redirect(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(Path, "home", return_value=Path(directory)), \
                analyzeperfmetrics.metrics_certificate() as (cert, key):
            metrics = Path(directory) / "metrics.csv"
            metrics.write_text(
                "GlobalInstanceId, KernelInfoId, SubDeviceId, QueryBeginTime[ns], Counter[%]\n"
                "9, 0, 0, 100, 42\n4, 1, 0, 200, 12\n"
            )
            (Path(directory) / "kernelinfo.csv").write_text('KernelInfoId, Kernel\n0, "kernel"\n1, "other"\n')
            args = SimpleNamespace(input=str(metrics), trace=None, eustall=False)
            loop = IOLoop()
            tls = ssl.create_default_context(cafile=cert)
            port = self.ephemeral_port()
            session = metrics_session.Session(port)
            server = create_server(args, loop, port=port, session=session, certfile=cert, keyfile=key)
            server.start()
            worker = threading.Thread(target=loop.start)
            worker.start()
            idle = socket.create_connection(("localhost", server.port), timeout=2)
            try:
                prefix, profile = self.authorize(port, tls, f"https://localhost:{port}", session.nonce)
                self.assertEqual(self.request(port, tls, "/favicon.ico")[0], 200)
                for path, expected in (("/host/0/7/3/9", 302),
                                       ("/host.example.com/1/7/3/9", 302),
                                       ("/host/0/7/3/invalid", 400),
                                       ("/host/0/7/x/9", 400)):
                    with self.subTest(path=path):
                        status, headers, _ = self.request(port, tls, prefix + path, headers=profile)
                        self.assertEqual(status, expected)
                        if expected == 302:
                            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
                            self.assertEqual(headers["Location"], prefix + "/perfdashboard?gid=9&pid=7&kernel_id=3")

                def document(gid):
                    app = prefix + "/perfdashboard"
                    sid = generate_session_id()
                    status, headers, _ = self.request(port, tls, f"{app}?gid={gid}",
                                                      headers={**profile, "Bokeh-Session-Id": sid})
                    self.assertEqual(status, 200)
                    self.assertEqual(headers["Referrer-Policy"], "no-referrer")
                    return server.get_session(app, sid).document

                messages = [model.text for model in document(9).select({"type": Div})]
                self.assertFalse(any("samples selected" in text for text in messages), messages)
                self.assertFalse(any("Kernel 9:" in text for text in messages), messages)
                root = document(2).roots[0]
                self.assertEqual(len(root.children), 1)
                self.assertIsInstance(root.children[0], Div)
                self.assertEqual(root.children[0].text, "No metric data collected or no metrics specified")
            finally:
                idle.close()
                loop.add_callback(server.stop)
                loop.add_callback(loop.stop)
                worker.join(timeout=5)
                loop.close(all_fds=True)
            self.assertFalse(worker.is_alive())


if __name__ == "__main__":
    unittest.main()