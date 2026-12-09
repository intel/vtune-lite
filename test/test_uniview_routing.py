import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from vtune_lite_tools import perfmetrics
from vtune_lite_tools import view as uniview


class RoutingTest(unittest.TestCase):
    def test_trace_access_logging_keeps_errors(self):
        handler = object.__new__(uniview.TraceLoadingHttpHandler)
        with patch.object(uniview.http.server.BaseHTTPRequestHandler, "log_request") as log:
            handler.log_request(200, 100)
            handler.log_request(304)
            log.assert_not_called()
            handler.log_request(404)
            log.assert_called_once_with(404, '-')

    def test_only_selected_trace_completes_the_request(self):
        handler = object.__new__(uniview.TraceLoadingHttpHandler)
        handler.send_error = Mock()
        handler.send_response = handler.send_header = handler.end_headers = Mock()
        handler.wfile = io.BytesIO()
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
            handler.do_GET()
            self.assertTrue(handler.server.done)
            self.assertEqual(handler.wfile.getvalue(), b"selected trace")

    def test_dashboard_is_opt_in(self):
        base = ["vtune-lite-view", "-t", "trace.json", "-m", "metrics.csv"]
        with patch.object(sys, "argv", base):
            self.assertFalse(uniview.ParseArguments().dashboard)
        with patch.object(sys, "argv", base + ["--dashboard"]):
            self.assertTrue(uniview.ParseArguments().dashboard)
        with patch.object(sys, "argv", base + ["--pdf"]), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                uniview.ParseArguments()

    def run_pdf_mode(self, directory, metrics_header, link, options):
        """Run the default PDF mode and return the options it forwards."""
        root = Path(directory)
        trace = root / "trace.json"
        trace.write_text(json.dumps({"traceEvents": [{"args": {"metrics": link}}]}))
        metrics = root / "metrics.csv"
        metrics.write_text(metrics_header + "\nkernel,100,1\n")
        argv = ["vtune-lite-view", "-t", str(trace), "-m", str(metrics)] + options
        route = "/test-route/trace.json"
        with patch.object(sys, "argv", argv), patch.object(
            uniview, "serve_trace", return_value=contextlib.nullcontext((route, None))
        ), patch.object(
            perfmetrics, "require_dependencies"
        ), patch.object(perfmetrics, "main") as run, patch.object(perfmetrics, "ParseArguments") as parse:
            self.assertIsNone(uniview.main())
        run.assert_called_once_with(parse.return_value, trace_route=route)
        return parse.call_args[0][0], str(metrics)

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
        self.assertEqual(forwarded, ["-f", str(config), "-p", metrics])


if __name__ == "__main__":
    unittest.main()