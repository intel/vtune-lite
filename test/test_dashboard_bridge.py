import contextlib
import asyncio
import http.client
import io
import ipaddress
import os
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
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bokeh.client import pull_session
from bokeh.models import Div
from bokeh.util.warnings import BokehUserWarning
from tornado.ioloop import IOLoop
from tornado.httpclient import HTTPRequest
from tornado.websocket import websocket_connect
from bokeh.util.token import generate_jwt_token, generate_session_id

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from vtune_lite_tools import perfdashboard
from vtune_lite_tools import perfmetrics as analyzeperfmetrics
from vtune_lite_tools import browser_trust
from vtune_lite_tools.metrics_redirect import metrics_redirect
from vtune_lite_tools.perfdashboard import (check_port_available, create_server, prewarm_session,
                           start_server_process, stop_owned_process)


class CertificateRegistrationTest(unittest.TestCase):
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

    def test_firefox_trust_check_is_read_only_and_compares_leaf(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch.dict(os.environ, BROWSER="firefox"):
            cert = Path(tmp) / "localhost.crt"
            analyzeperfmetrics.GenerateSelfSignedCertificate(cert, Path(tmp) / "key")
            db = Path(tmp) / ".mozilla/firefox/test.default"
            db.mkdir(parents=True)
            (db.parent / "profiles.ini").write_text("[InstallA]\nDefault=test.default\n")
            (db / "cert9.db").touch()
            with patch.object(shutil, "which", return_value=None), \
                    patch.object(browser_trust.platform, "freedesktop_os_release", return_value={"ID": "ubuntu"}):
                hint = browser_trust._trust_hint(cert)
                self.assertIn("whether Firefox trusts", hint)
                self.assertIn("libnss3-tools", hint)
                self.assertNotIn("dnf install", hint)
                self.assertIn(f"certutil -A -d sql:{db}", hint)
            with patch.object(shutil, "which", return_value="certutil"), \
                    patch.object(subprocess, "check_output", return_value=b"") as read:
                self.assertIn(f"sql:{db}", browser_trust._trust_hint(cert))
                self.assertEqual(read.call_args.args[0], ["certutil", "-L", "-d", f"sql:{db}"])
                import hashlib
                digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).digest().hex(":")
                record = f"Certificate:\nFingerprint (SHA-256):\n {digest}\nSSL Flags:\n Trusted\nEmail Flags:\n"
                read.side_effect = [b"a custom nickname    P,,\n", record.encode()]
                self.assertIsNone(browser_trust._trust_hint(cert))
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
            expiration = x509.load_pem_x509_certificate(original).not_valid_after_utc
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
                self.assertGreater(renewed.not_valid_after_utc, expiration)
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
                server = create_server(args, loop, port=0)
            self.assertTrue(addresses, "server did not bind any sockets")
            self.assertTrue(all(ipaddress.ip_address(a).is_loopback for a in addresses), addresses)
        finally:
            if server is not None:
                server.stop()
            loop.close(all_fds=True)

    def test_metrics_listener_is_loopback_only(self):
        addresses = []
        requests = [("/host/0/7/3/9", 200)]
        responses = []
        public_port = None

        @contextlib.contextmanager
        def ephemeral_redirect(backend, port):
            nonlocal public_port
            with metrics_redirect(backend, 0) as public_port:
                yield

        class ProbeServer(analyzeperfmetrics.HTTPServer):
            def __init__(self, address, handler):
                # Preserve the production bind address, but let the OS choose a free port.
                super().__init__((address[0], 0), handler)
                self.timeout = 5

            def serve_forever(self):
                addresses.append(self.socket.getsockname()[0])
                def serve_requests():
                    for _ in requests:
                        self.handle_request()
                worker = threading.Thread(target=serve_requests)
                worker.start()
                try:
                    for path, code in requests:
                        with contextlib.closing(http.client.HTTPConnection("localhost", public_port, timeout=5)) as client:
                            client.request("GET", path)
                            resp = client.getresponse()
                            assert (resp.status, resp.getheader("Location"), resp.read()) == (
                                307, f"https://localhost:{public_port}{path}", b"")
                        with contextlib.closing(http.client.HTTPSConnection(
                                "localhost", public_port, timeout=5, context=ssl.create_default_context(
                                    cafile=Path.home() / ".vtune_lite/localhost.crt"))) as client:
                            client.request("GET", path)
                            resp = client.getresponse()
                            responses.append((resp.status, code, resp.read()))
                finally:
                    worker.join(timeout=5)

        metrics = MagicMock(is_eustall=False)
        metrics.get_device.return_value.get_device_data.return_value.shape = (1, 1)
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch("vtune_lite_tools.metrics_redirect.metrics_redirect", ephemeral_redirect), \
                patch.object(analyzeperfmetrics, "HTTPServer", ProbeServer), patch.object(
            analyzeperfmetrics, "HttpAnalyzePerfMetrics",
                        return_value=(None, io.BytesIO(b"test report"))) as render:
            analyzeperfmetrics.PerfMetricsHTTPServer(analyzeperfmetrics.ParseArguments(["--http", "metrics.csv"]), metrics)
        render.assert_called_once()
        self.assertEqual(responses, [(200, 200, b"test report")])
        self.assertTrue(addresses, "server did not bind any sockets")
        self.assertTrue(all(ipaddress.ip_address(a).is_loopback for a in addresses), addresses)

    def test_https_serves_direct_kernel_link(self):
        requests = []
        real_generate = analyzeperfmetrics.GenerateSelfSignedCertificate
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)):
            trust = Path(tmp) / "server.crt"
            def generate(cert, key):
                real_generate(cert, key)
                trust.write_bytes(Path(cert).read_bytes())

            class LocalServer(analyzeperfmetrics.HTTPServer):
                def __init__(self, address, handler):
                    super().__init__((address[0], 0), handler)
                    self.timeout = 3

                def serve_forever(server):
                    def serve_both():
                        server.handle_request()
                        server.handle_request()
                    worker = threading.Thread(target=serve_both)
                    worker.start()
                    try:
                        legacy = ssl.create_default_context(cafile=str(trust))
                        legacy.maximum_version = ssl.TLSVersion.TLSv1_2
                        with self.assertRaises(ssl.SSLError), contextlib.closing(http.client.HTTPSConnection(
                                "localhost", server.server_port, timeout=5, context=legacy)) as client:
                            client.connect()
                        with contextlib.closing(http.client.HTTPSConnection(
                                "localhost", server.server_port, timeout=5,
                                context=ssl.create_default_context(cafile=str(trust)))) as client:
                            client.connect()
                            self.assertEqual(client.sock.version(), "TLSv1.3")
                            client.request("GET", "/host/0/7/3/9")
                            response = client.getresponse()
                            requests.append((response.status, response.getheader("Referrer-Policy"), response.read()))
                    finally:
                        worker.join(timeout=5)

            metrics = MagicMock(is_eustall=False)
            metrics.get_device.return_value.get_device_data.return_value.shape = (1, 1)
            with patch.object(analyzeperfmetrics, "HTTPServer", LocalServer), patch.object(
                analyzeperfmetrics, "GenerateSelfSignedCertificate", side_effect=generate
            ), patch.object(analyzeperfmetrics, "HttpAnalyzePerfMetrics", return_value=(None, io.BytesIO(b"report"))):
                analyzeperfmetrics.PerfMetricsHTTPServer(
                    SimpleNamespace(https=True, http=False, certificate=None, key=None), metrics)
            self.assertEqual(requests, [(200, "no-referrer", b"report")])

    def test_duplicate_reference_warning_filter(self):
        args = SimpleNamespace(input="metrics.csv", trace=None, eustall=True)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with patch("vtune_lite_tools.perfdashboard.Server"), patch("vtune_lite_tools.perfdashboard.ScriptHandler"):
                create_server(args)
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
            with self.assertRaises(PermissionError), analyzeperfmetrics.metrics_certificate():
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

    def test_dashboard_direct_https_and_secure_websocket(self):
        args = SimpleNamespace(input="metrics.csv", trace=None, eustall=True)
        loop = IOLoop()
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                analyzeperfmetrics.metrics_certificate() as (cert, tls_key):
            context = ssl.create_default_context(cafile=cert)
            server = create_server(args, loop, port=0, certfile=cert, keyfile=tls_key)
            server.start()
            worker = threading.Thread(target=loop.start)
            worker.start()
            with contextlib.ExitStack() as stack:
                stack.callback(loop.close, all_fds=True)
                stack.callback(worker.join, 5)
                stack.callback(loop.add_callback, loop.stop)
                stack.callback(loop.add_callback, server.stop)
                public = stack.enter_context(metrics_redirect(server.port, 0))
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
                with contextlib.closing(http.client.HTTPSConnection(
                        "localhost", public, context=context, timeout=5)) as client:
                    client.request("GET", "/host/0/7/3/9")
                    self.assertEqual(client.getresponse().status, 302)

                async def connect():
                    request = HTTPRequest(f"wss://localhost:{public}/perfdashboard/ws",
                                          ssl_options=context, connect_timeout=5)
                    ws = await websocket_connect(request, subprotocols=["bokeh", generate_jwt_token(generate_session_id())])
                    try:
                        self.assertIsNotNone(await asyncio.wait_for(ws.read_message(), timeout=5))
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
        with patch("http.client.HTTPConnection"), contextlib.redirect_stdout(output):
            prewarm_session()
        self.assertEqual(output.getvalue(), "")

    def test_server_process_command(self):
        proc = MagicMock(**{"poll.return_value": None})
        output = io.StringIO()
        with patch("vtune_lite_tools.perfdashboard.check_port_available") as check, patch(
            "vtune_lite_tools.perfdashboard.subprocess.Popen", return_value=proc
        ) as spawn, patch("vtune_lite_tools.perfdashboard.socket.create_connection"), patch(
            "vtune_lite_tools.perfdashboard.time.sleep"
        ), patch("vtune_lite_tools.perfdashboard.prewarm_session") as prewarm, contextlib.redirect_stdout(output):
            started = start_server_process("metrics.csv", trace="trace.json", eustall=True)
        self.assertIs(started, proc)
        check.assert_called_once_with(8000)
        prewarm.assert_not_called()
        self.assertEqual(spawn.call_args.kwargs["env"]["VTUNE_LITE_DASHBOARD_PREWARM"], "1")
        command = spawn.call_args[0][0]
        self.assertEqual(command[1], str(Path(perfdashboard.__file__).resolve()))
        self.assertEqual(command[2:], [str(Path("metrics.csv").resolve()),
                                       "--trace", str(Path("trace.json").resolve()), "--eustall"])
        self.assertIn("https://localhost:8000/perfdashboard", output.getvalue())

    def test_idle_connection_does_not_block_kernel_redirect(self):
        with tempfile.TemporaryDirectory() as directory:
            metrics = Path(directory) / "metrics.csv"
            metrics.write_text(
                "GlobalInstanceId, KernelInfoId, SubDeviceId, QueryBeginTime[ns], Counter[%]\n"
                "9, 0, 0, 100, 42\n4, 1, 0, 200, 12\n"
            )
            (Path(directory) / "kernelinfo.csv").write_text('KernelInfoId, Kernel\n0, "kernel"\n1, "other"\n')
            args = SimpleNamespace(input=str(metrics), trace=None, eustall=False)
            loop = IOLoop()
            server = create_server(args, loop, port=0)
            server.start()
            worker = threading.Thread(target=loop.start)
            worker.start()
            idle = socket.create_connection(("localhost", server.port), timeout=2)
            try:
                for path, expected in (("/host/0/7/3/9", 302),
                                       ("/host.example.com/1/7/3/9", 302),
                                       ("/perfdashboard?gid=9", 200),
                                       ("/host/0/7/3/invalid", 400),
                                       ("/host/0/7/x/9", 400),
                                       ("/favicon.ico", 200)):
                    with self.subTest(path=path):
                        client = http.client.HTTPConnection("localhost", server.port, timeout=10)
                        try:
                            client.request("GET", path)
                            response = client.getresponse()
                            self.assertEqual(response.status, expected)
                            if expected in (200, 302) and path != "/favicon.ico":
                                self.assertEqual(response.getheader("Referrer-Policy"), "no-referrer")
                            if expected == 302:
                                self.assertEqual(response.getheader("Location"),
                                                 "/perfdashboard?gid=9&pid=7&kernel_id=3")
                            response.read()
                        finally:
                            client.close()
                session = pull_session(url=f"http://localhost:{server.port}/perfdashboard",
                                       arguments={"gid": "9"})
                try:
                    messages = [model.text for model in session.document.select({"type": Div})]
                    self.assertFalse(any("samples selected" in text for text in messages), messages)
                    self.assertFalse(any("Kernel 9:" in text for text in messages), messages)
                finally:
                    session.close()
                session = pull_session(url=f"http://localhost:{server.port}/perfdashboard",
                                       arguments={"gid": "2"})
                try:
                    messages = [model.text for model in session.document.select({"type": Div})]
                    self.assertIn("No metric data collected or no metrics specified", messages)
                    root = session.document.roots[0]
                    self.assertEqual(len(root.children), 1)
                    self.assertIsInstance(root.children[0], Div)
                    self.assertEqual(root.children[0].text,
                                     "No metric data collected or no metrics specified")
                finally:
                    session.close()
            finally:
                idle.close()
                loop.add_callback(server.stop)
                loop.add_callback(loop.stop)
                worker.join(timeout=5)
                loop.close(all_fds=True)
            self.assertFalse(worker.is_alive())


if __name__ == "__main__":
    unittest.main()