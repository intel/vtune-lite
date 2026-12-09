import contextlib
import asyncio
import http.client
import io
import ipaddress
import os
import stat
import socket
import ssl
import sys
import tempfile
import threading
import unittest
import warnings
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bokeh.client import pull_session
from bokeh.models import Div
from bokeh.util.warnings import BokehUserWarning
from tornado.ioloop import IOLoop
from tornado.httpclient import HTTPClientError, HTTPRequest
from tornado.websocket import websocket_connect
from bokeh.util.token import generate_jwt_token, generate_session_id

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from vtune_lite_tools import perfdashboard
from vtune_lite_tools import perfmetrics as analyzeperfmetrics
from vtune_lite_tools.perfdashboard import (check_port_available, create_server, prewarm_session,
                           start_server_process, stop_owned_process)


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.key = perfdashboard.metrics_access.new_key()
        self.prefix = perfdashboard.metrics_access.private_route(self.key)

    def test_view_starts_browser_with_private_file_not_capabilities(self):
        access = perfdashboard.metrics_access
        route = f"/{access.new_key()}/trace.pftrace"
        with patch.object(access.webbrowser, "open_new_tab") as browser, contextlib.redirect_stderr(io.StringIO()):
            with access.unlock_link(self.key, 8123, trace_path=route):
                uri = browser.call_args.args[0]
                self.assertEqual(urlsplit(uri).scheme, "file")
                self.assertNotIn(self.key, uri)
                self.assertNotIn(route, uri)
                page = Path(url2pathname(urlsplit(uri).path))
                start = page.read_text(encoding="utf-8")
                self.assertIn(f"/_unlock#{self.key}:{route}", start)
                self.assertTrue(page.with_name("unlock.html").is_file())
            self.assertFalse(page.exists())
            browser.reset_mock()
            with access.unlock_link(self.key, 8123):
                browser.assert_not_called()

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
                server = create_server(args, loop, port=0, key=self.key)
            self.assertTrue(addresses, "server did not bind any sockets")
            self.assertTrue(all(ipaddress.ip_address(a).is_loopback for a in addresses), addresses)
        finally:
            if server is not None:
                server.stop()
            loop.close(all_fds=True)

    def test_metrics_listener_is_loopback_only(self):
        addresses = []
        requests = [("/host/0/7/3/9", 403), ("/_unlock", 200),
                    (self.prefix + "/host/0/7/3/9", 200)]
        responses = []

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
                        with contextlib.closing(http.client.HTTPConnection(
                                "localhost", self.server_port, timeout=5)) as client:
                            client.request("GET", path)
                            resp = client.getresponse()
                            responses.append((resp.status, code, resp.read()))
                finally:
                    worker.join(timeout=5)

        metrics = MagicMock(is_eustall=False)
        metrics.get_device.return_value.get_device_data.return_value.shape = (1, 1)
        with patch.object(analyzeperfmetrics, "HTTPServer", ProbeServer), patch.object(
            perfdashboard.metrics_access, "new_key", return_value=self.key
        ), patch.object(analyzeperfmetrics, "HttpAnalyzePerfMetrics",
                        return_value=(None, io.BytesIO(b"test report"))) as render:
            analyzeperfmetrics.PerfMetricsHTTPServer(SimpleNamespace(https=False), metrics)
        render.assert_called_once()
        for status, expected, body in responses[:2]:
            self.assertEqual(status, expected)
            self.assertIn(b"private unlock link", body)
        self.assertEqual(responses[2], (200, 200, b"test report"))
        self.assertTrue(addresses, "server did not bind any sockets")
        self.assertTrue(all(ipaddress.ip_address(a).is_loopback for a in addresses), addresses)

    def test_https_unlock_uses_launch_grant_not_certificate_key(self):
        requests = []
        access = perfdashboard.metrics_access
        real_generate = analyzeperfmetrics.GenerateSelfSignedCertificate
        with tempfile.TemporaryDirectory() as tmp:
            trust = Path(tmp) / "server.crt"
            def generate(cert, key):
                real_generate(cert, key)
                trust.write_bytes(Path(cert).read_bytes())

            class LocalServer(analyzeperfmetrics.HTTPServer):
                def __init__(self, address, handler):
                    super().__init__((address[0], 0), handler)
                    self.timeout = 3

                def serve_forever(server):
                    for candidate in (access.new_key(), self.key):
                        worker = threading.Thread(target=server.handle_request)
                        worker.start()
                        try:
                            with contextlib.closing(http.client.HTTPSConnection(
                                    "localhost", server.server_port, timeout=5,
                                    context=ssl.create_default_context(cafile=str(trust)))) as client:
                                client.request("POST", "/_unlock", headers={"X-VTune-Grant": candidate})
                                response = client.getresponse()
                                requests.append((response.status, response.getheader("Referrer-Policy")))
                                response.read()
                        finally:
                            worker.join(timeout=5)

            stale = access.new_key()
            with patch.object(analyzeperfmetrics, "HTTPServer", LocalServer), patch.object(
                analyzeperfmetrics, "GenerateSelfSignedCertificate", side_effect=generate
            ), patch.object(access, "new_key", side_effect=[self.key, stale]), patch.object(
                access, "unlock_link", return_value=contextlib.nullcontext()) as launch:
                analyzeperfmetrics.PerfMetricsHTTPServer(
                    SimpleNamespace(https=True, certificate=None, key=None), None)
            launch.assert_called_once_with(self.key, 8000, https=True, trace_path=None)
            self.assertEqual(requests, [(403, "no-referrer"), (204, "no-referrer")])

    def test_duplicate_reference_warning_filter(self):
        args = SimpleNamespace(input="metrics.csv", trace=None, eustall=True)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with patch("vtune_lite_tools.perfdashboard.Server"), patch("vtune_lite_tools.perfdashboard.ScriptHandler"):
                create_server(args, key=self.key)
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
                    self.assertEqual(key.parent.parent, Path(home).resolve() / ".vtune_lite")
                    self.assertEqual(stat.S_IMODE(key.parent.parent.stat().st_mode), 0o700)
                    self.assertEqual(stat.S_IMODE(key.parent.stat().st_mode), 0o700)
                    self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
                    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
                self.assertFalse(key.parent.exists())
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

    def test_dashboard_https_unlock_and_secure_websocket(self):
        args = SimpleNamespace(input="metrics.csv", trace=None, eustall=True)
        loop = IOLoop()
        with analyzeperfmetrics.metrics_certificate() as (cert, tls_key):
            context = ssl.create_default_context(cafile=cert)
            server = create_server(args, loop, port=0, key=self.key, certfile=cert, keyfile=tls_key)
            server.start()
            worker = threading.Thread(target=loop.start)
            worker.start()
            try:
                with contextlib.closing(http.client.HTTPSConnection(
                        "localhost", server.port, context=context, timeout=5)) as client:
                    client.request("POST", "/_unlock", headers={"X-VTune-Grant": self.key})
                    self.assertEqual(client.getresponse().status, 204)

                async def connect():
                    request = HTTPRequest(f"wss://localhost:{server.port}{self.prefix}/perfdashboard/ws",
                                          ssl_options=context, connect_timeout=5)
                    ws = await websocket_connect(request, subprotocols=["bokeh", generate_jwt_token(generate_session_id())])
                    try:
                        self.assertIsNotNone(await asyncio.wait_for(ws.read_message(), timeout=5))
                    finally:
                        ws.close()
                asyncio.run(connect())
            finally:
                loop.add_callback(server.stop)
                loop.add_callback(loop.stop)
                worker.join(timeout=5)
                loop.close(all_fds=True)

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
            prewarm_session(key=self.key)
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
        self.assertIn("http://localhost:8000/perfdashboard", output.getvalue())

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
            server = create_server(args, loop, port=0, key=self.key)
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
                            client.request("GET", path if path == "/favicon.ico" else self.prefix + path)
                            response = client.getresponse()
                            self.assertEqual(response.status, expected)
                            if expected in (200, 302) and path != "/favicon.ico":
                                self.assertEqual(response.getheader("Referrer-Policy"), "no-referrer")
                            if expected == 302:
                                self.assertEqual(response.getheader("Location"),
                                                 self.prefix + "/perfdashboard?gid=9&pid=7&kernel_id=3")
                            response.read()
                        finally:
                            client.close()
                        old_prefix = perfdashboard.metrics_access.private_route(perfdashboard.metrics_access.new_key())
                        for prefix in ("", old_prefix):
                            with contextlib.closing(http.client.HTTPConnection("localhost", server.port, timeout=5)) as client:
                                client.request("GET", prefix + "/perfdashboard")
                                response = client.getresponse()
                                self.assertIn(response.status, (403, 404))
                                response.read()

                            async def denied_socket():
                                with self.assertRaises(HTTPClientError) as error:
                                    await websocket_connect(
                                        f"ws://localhost:{server.port}{prefix}/perfdashboard/ws",
                                        subprotocols=["bokeh", generate_jwt_token(generate_session_id())])
                                self.assertIn(error.exception.code, (403, 404))
                            asyncio.run(denied_socket())
                        for candidate, status in ((self.key, 204), (old_prefix.split("/")[-1], 403)):
                            with contextlib.closing(http.client.HTTPConnection("localhost", server.port, timeout=5)) as client:
                                client.request("POST", "/_unlock", headers={"X-VTune-Grant": candidate})
                                response = client.getresponse()
                                self.assertEqual(response.status, status)
                                response.read()
                client = http.client.HTTPConnection("localhost", server.port, timeout=10)
                try:
                    client.request("GET", "/perfdashboard?gid=9")
                    response = client.getresponse()
                    self.assertEqual(response.status, 403)
                    page = response.read()
                    self.assertIn(b"private unlock link", page)
                    self.assertNotIn(self.key.encode(), page)
                finally:
                    client.close()
                session = pull_session(url=f"http://localhost:{server.port}{self.prefix}/perfdashboard",
                                       arguments={"gid": "9"})
                try:
                    messages = [model.text for model in session.document.select({"type": Div})]
                    self.assertFalse(any("samples selected" in text for text in messages), messages)
                    self.assertFalse(any("Kernel 9:" in text for text in messages), messages)
                finally:
                    session.close()
                session = pull_session(url=f"http://localhost:{server.port}{self.prefix}/perfdashboard",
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