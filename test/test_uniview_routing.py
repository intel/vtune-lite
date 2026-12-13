import contextlib
import io
import json
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import vtune_lite_tools
from vtune_lite_tools import perfmetrics
from vtune_lite_tools import view as uniview


class RoutingTest(unittest.TestCase):
    def test_renewal_precedes_view_and_still_works_alone(self):
        with tempfile.TemporaryDirectory() as capture:
            for options in ([], ["--result-dir", capture, "--dashboard"]):
                events = []
                @contextlib.contextmanager
                def enroll(*, enroll):
                    self.assertTrue(enroll)
                    events.append("enroll")
                    yield "localhost.crt", "localhost.key"
                def dashboard_import(name):
                    events.append("dashboard")
                    raise ImportError("test stop")
                with patch.object(sys, "argv", ["vtune-lite-view", "--enable-cert-renewal", *options]), \
                        patch.object(perfmetrics, "metrics_certificate", enroll), \
                        patch.object(uniview, "import_module", dashboard_import), \
                        contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(uniview.main(), 1 if options else 0)
                    self.assertEqual(events, ["enroll", "dashboard"] if options else ["enroll"])

    def test_trace_errors_log_only_status_even_during_request_parsing(self):
        route = "/private-test-route/trace.json"
        for line, code in [(f"GET {route}?v=1 HTTP/1.0", 404),
                           (f"OPTIONS {route} HTTP/1.0", 501),
                           (f"GET {route} not-a-version", 400)]:
            with self.subTest(code=code):
                request = Mock()
                request.makefile.return_value = io.BytesIO((line + "\r\n\r\n").encode())
                with contextlib.redirect_stderr(io.StringIO()) as log:
                    uniview.TraceLoadingHttpHandler(request, ("127.0.0.1", 1),
                                                    Mock(trace_path=route))
                self.assertIn(str(code), log.getvalue())
                self.assertNotIn(route, log.getvalue())

    def test_only_selected_trace_completes_the_request(self):
        handler = object.__new__(uniview.TraceLoadingHttpHandler)
        handler.send_error = Mock()
        handler.send_response = handler.send_header = handler.end_headers = Mock()
        handler.wfile = io.BytesIO()
        handler.connection = Mock()
        with tempfile.TemporaryFile() as trace:
            trace.write(b"selected trace")
            trace.flush()
            handler.server = Mock(trace=trace, trace_path="/ticket/trace.json",
                                  trace_type="application/json", done=False)
            handler.path = "/"
            handler.do_GET()
            handler.send_error.assert_called_once_with(404)
            self.assertFalse(handler.server.done)
            self.assertEqual(handler.wfile.getvalue(), b"")
            handler.path = handler.server.trace_path
            handler.do_HEAD()
            self.assertFalse(handler.server.done)
            handler.connection.settimeout.assert_not_called()
            handler.do_GET()
            handler.connection.settimeout.assert_called_once_with(None)
            self.assertTrue(handler.server.done)
            self.assertEqual(handler.wfile.getvalue(), b"selected trace")

    def test_cleanup_interrupts_accepted_request_and_rejects_late_accept(self):
        accepted = threading.Event()
        handler = uniview.TraceLoadingHttpHandler
        setup = handler.setup

        def signal_setup(request):
            setup(request)
            accepted.set()

        with patch.object(handler, "setup", signal_setup), tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "trace.json"
            trace.write_bytes(b"[]")
            with contextlib.ExitStack() as stack, socket.socket() as client:
                server = stack.enter_context(uniview.serve_trace(trace, port=0))
                client.connect(server.server_address)
                self.assertTrue(accepted.wait(2))
                active = server.active
                cleanup = threading.Thread(target=stack.pop_all().close)
                cleanup.start()
                try:
                    self.assertTrue(server.finished.wait(2))
                finally:
                    client.close()
                    cleanup.join(2)
                self.assertFalse(cleanup.is_alive())
                self.assertFalse(server.verify_request(Mock(), ("127.0.0.1", 1)))
                self.assertEqual(active.fileno(), -1)
                self.assertTrue(server.trace.closed)

    def test_trace_only_keeps_private_page_until_delivery(self):
        server = Mock(done=False, trace_path="/private/trace.json")
        with patch.object(uniview, "serve_trace", return_value=contextlib.nullcontext(server)), \
                patch.object(uniview.metrics_access, "open_trace_page") as open_page:
            page = open_page.return_value
            server.finished.wait.side_effect = lambda: page.__exit__.assert_not_called()
            uniview.LoadTrace("trace.json")
            open_page.assert_called_once_with(server.trace_path)
            page.__enter__.assert_called_once()
            server.finished.wait.assert_called_once()
            page.__exit__.assert_called_once()

    def test_dashboard_is_opt_in(self):
        base = ["vtune-lite-view", "-t", "trace.json", "-m", "metrics.csv"]
        with patch.object(sys, "argv", base):
            self.assertFalse(uniview.ParseArguments().dashboard)
        with patch.object(sys, "argv", base + ["--dashboard"]):
            self.assertTrue(uniview.ParseArguments().dashboard)
        with patch.object(sys, "argv", base + ["--pdf"]), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                uniview.ParseArguments()

    def test_dashboard_missing_bokeh_fails_before_reading_trace(self):
        launcher = Path(__file__).resolve().parents[1] / "scripts" / "vtune-lite-tool"
        result = subprocess.run([sys.executable, "-I", "-S", str(launcher), "view", "-t", "missing.pftrace", "--dashboard"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertIn("bokeh", result.stderr)
        self.assertIn(sys.executable, result.stderr)
        self.assertIn(f'pip install -r "{launcher.parents[1] / "requirements.txt"}"', result.stderr)
        self.assertEqual(result.stdout, "")

    def test_installed_dashboard_hint_does_not_require_a_checkout(self):
        manifest = Path(__file__).resolve().parents[1] / "requirements.txt"
        with patch.object(uniview, "__file__", "/usr/share/vtune-lite/python/vtune_lite_tools/view.py"):
            hint = uniview._dashboard_install_hint()
        self.assertNotIn("requirements.txt", hint)
        for line in manifest.read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                self.assertIn(f'"{line.replace(" ", "")}"', hint)

    def test_dashboard_stops_before_removing_parent_owned_launch_directory(self):
        dashboard = Mock()
        proc = dashboard.start_server_process.return_value
        dashboard.wait_for_exit.side_effect = KeyboardInterrupt
        directory = Path("dashboard-private-directory")

        @contextlib.contextmanager
        def private_directory():
            try:
                yield directory
            finally:
                dashboard.stop_owned_process.assert_called_once_with(proc)

        with patch.object(vtune_lite_tools, "perfdashboard", dashboard, create=True), \
                patch.object(uniview.metrics_access, "private_directory", private_directory):
            with self.assertRaises(KeyboardInterrupt):
                uniview._run_metrics(Mock(dashboard=True, certificate=None, key=None), Mock(), "metrics.csv",
                                     "trace.json", "/test/trace.json", True)
        dashboard.start_server_process.assert_called_once_with(
            "metrics.csv", trace="trace.json", eustall=True, trace_route="/test/trace.json",
            directory=directory, certificate=None, tls_key=None)

    def run_pdf_mode(self, directory, metrics_header, link, options, *, result=None,
                     error=None, delivered=False, expected=None, fallback=False):
        """Run the default PDF mode and return the options it forwards."""
        root = Path(directory)
        trace = root / "trace.json"
        trace.write_text(json.dumps({"traceEvents": [{"args": {"metrics": link}}]}))
        metrics = root / "metrics.csv"
        metrics.write_text(metrics_header + "\nkernel,100,1\n")
        argv = ["vtune-lite-view", "-t", str(trace), "-m", str(metrics)] + options
        route = "/test-route/trace.json"
        server = Mock(trace_path=route, done=delivered)
        with patch.object(sys, "argv", argv), patch.object(
            uniview, "serve_trace", return_value=contextlib.nullcontext(server)
        ), patch.object(
            perfmetrics, "require_dependencies"
        ), patch.object(perfmetrics, "main", return_value=result, side_effect=error) as run, \
                patch.object(perfmetrics, "ParseArguments") as parse, \
                patch.object(uniview.metrics_access, "open_trace_page") as open_page:
            self.assertEqual(uniview.main(), expected)
            if fallback:
                open_page.assert_called_once_with(route)
                server.finished.wait.assert_called_once()
            else:
                open_page.assert_not_called()
        run.assert_called_once_with(parse.return_value, trace_route=route)
        return parse.call_args[0][0], str(metrics)

    def test_metrics_failure_falls_back_only_if_trace_still_pending(self):
        header = "Pid,KernelId,Source,Offset,Instruction,Dependency,Active[Events]"
        for result, error, delivered, expected, fallback in [
                (1, None, False, 1, True), (None, OSError("bind failed"), False, 1, True),
                (1, None, True, 1, False), (None, KeyboardInterrupt(), False, 0, False)]:
            with self.subTest(result=result, error=error, delivered=delivered), \
                    tempfile.TemporaryDirectory() as directory:
                self.run_pdf_mode(directory, header, "", [], result=result, error=error,
                                  delivered=delivered, expected=expected, fallback=fallback)

    def test_pdf_mode_forwards_stall_options(self):
        with tempfile.TemporaryDirectory() as directory:
            forwarded, metrics = self.run_pdf_mode(
                directory,
                '\n=== Device #0 Metrics ===\nPid,KernelId,Source,Offset,Instruction,Dependency,Active[Events]',
                "http://localhost:8000/host/0/7/3/9",
                ["-n", "3"],
            )
        self.assertEqual(forwarded, ["-n", "3", "-q", metrics])

    def test_pdf_mode_routes_split_stall_table(self):
        with tempfile.TemporaryDirectory() as directory:
            forwarded, metrics = self.run_pdf_mode(
                directory, "Pid,KernelId,Source,Offset,Instruction,Dependency,Active[Events]",
                "http://localhost:8000/kernel/9", [],
            )
        self.assertEqual(forwarded[-2:], ["-q", metrics])

    def test_pdf_mode_forwards_config_and_https_links(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "view.txt"
            config.write_text("")
            forwarded, metrics = self.run_pdf_mode(
                directory, "GlobalInstanceId,KernelInfoId,Active[%]",
                "https://localhost:8000/host/0/7/3/9", ["-f", str(config)],
            )
        self.assertEqual(forwarded, ["-f", str(config), "-q", metrics])


if __name__ == "__main__":
    unittest.main()