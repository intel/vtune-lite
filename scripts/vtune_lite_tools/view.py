#==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

import argparse
import http.server
from importlib import import_module
import os
import shutil
import signal
import socket
import threading
from contextlib import contextmanager, ExitStack
import sys
import json
import gc
import re
from pathlib import Path

from vtune_lite_tools import metrics_access
from vtune_lite_tools.mergetrace import merge_trace_files, MergePerfettoTraces


def parse_args(argparser):
    args = argparser.parse_args()
    if args.enable_cert_renewal:
        if args.certificate or args.key:
            argparser.error("--enable-cert-renewal manages only the default localhost certificate, not --certificate/--key")
        if len(sys.argv) == 2:
            return args
    if args.result_dir:
        if not os.path.exists(args.result_dir):
            argparser.error(f"Result directory '{args.result_dir}' does not exist")
        if not os.path.isdir(args.result_dir):
            argparser.error(f"Result directory '{args.result_dir}' is not a directory")
        if args.trace:
            argparser.error("--result-dir cannot be used together with --trace")
        if args.metrics:
            argparser.error("--result-dir cannot be used together with --metrics")
    else:
        if not args.trace:
            argparser.error("--trace is required when --result-dir is not provided")

    if args.ranks and not args.result_dir:
        argparser.error("--ranks can only be used with --result-dir")
    return args
            
def ParseArguments():
    argparser = argparse.ArgumentParser(description = "View trace and hardware metrics in https://ui.perfetto.dev")
    argparser.add_argument('-t', '--trace', help = "trace file (.pftrace or legacy .json)")
    argparser.add_argument('-f', '--config', help = "metric view config file ")
    argparser.add_argument('-m', '--metrics', help = "hardware performance metrics file (stall sampling, or query/time-based with -f)")
    argparser.add_argument('-n', '--numtopstalls', type = int, default = 10, help = "number of top most expensive stalls of each type to report for stall analysis(10 default, -1 unlimited)")
    argparser.add_argument('--dashboard', action = 'store_true', help = "open the interactive Bokeh dashboard instead of the default static matplotlib PDF")
    argparser.add_argument('--certificate', help="localhost certificate for HTTPS metrics (use with --key)")
    argparser.add_argument('--key', help="private key for the HTTPS metrics certificate")
    argparser.add_argument('--enable-cert-renewal', action='store_true',
                           help="enable renewal for the default localhost certificate before viewing; use alone to enroll and exit")
    argparser.add_argument('--result-dir', help = "directory that holds metrics files and trace file")
    argparser.add_argument('--ranks', type=int, nargs='+', help='list of MPI ranks to include in merge (e.g., --ranks 0 1 2)')
    
    args = parse_args(argparser)
         
    return args

class TraceLoadingHttpHandler(http.server.BaseHTTPRequestHandler):
    timeout = 5

    def log_request(self, code='-', size='-'):
        if isinstance(code, int) and code >= 400:
            print(f"Trace request returned HTTP {int(code)}", file=sys.stderr)

    def log_message(self, format, *args):
        # Even parse errors can contain arbitrary request text (and the route).
        pass

    def end_headers(self):
        self.send_header('Access-Control-Allow-Origin',  'https://ui.perfetto.dev')
        self.send_header('Cache-Control', 'no-store')
        super().end_headers()

    def _trace_headers(self):
        if self.path != self.server.trace_path:
            self.send_error(404)
            return False
        self.send_response(200)
        self.send_header('Content-Type', self.server.trace_type)
        self.send_header('Content-Length', str(os.fstat(self.server.trace.fileno()).st_size))
        self.end_headers()
        return True

    def do_HEAD(self):
        self._trace_headers()

    def do_GET(self):
        if self._trace_headers():
            self.connection.settimeout(None)
            self.server.trace.seek(0)
            shutil.copyfileobj(self.server.trace, self.wfile)
            self.server.done = True

class _TraceServer(http.server.HTTPServer):
    def __init__(self, *args):
        super().__init__(*args)
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.finished = threading.Event()
        self.active = None

    def verify_request(self, request, client_address):
        # Register before dispatch, or reject if shutdown raced with accept.
        with self.lock:
            if self.stopping.is_set():
                return False
            self.active = request
            return True

    def shutdown_request(self, request):
        with self.lock:
            self.active = None
        super().shutdown_request(request)

    def stop(self):
        with self.lock:
            self.stopping.set()
            if self.active is not None:
                try:
                    self.active.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # The peer may already have disconnected.

    def handle_error(self, request, client_address):
        if not self.stopping.is_set():
            print("Trace transfer failed", file=sys.stderr)


@contextmanager
def serve_trace(tracefile, *, port=9001):
    with open(tracefile, 'rb') as trace, _TraceServer(
        ('127.0.0.1', port), TraceLoadingHttpHandler
    ) as httpd:
        is_json = Path(tracefile).suffix.lower() == '.json'
        httpd.trace = trace
        httpd.trace_type = 'application/json' if is_json else 'application/octet-stream'
        httpd.trace_path = f"/{metrics_access.new_key()}/trace.{'json' if is_json else 'pftrace'}"
        httpd.done = False
        httpd.timeout = 0.25

        def deliver():
            try:
                while not httpd.done and not httpd.stopping.is_set():
                    httpd.handle_request()
            finally:
                httpd.server_close()
                trace.close()
                httpd.finished.set()

        worker = threading.Thread(target=deliver)
        worker.start()
        try:
            yield httpd
        finally:
            httpd.stop()
            worker.join()


def _open_pending_trace(server):
    if not server.done:
        with metrics_access.open_trace_page(server.trace_path):
            server.finished.wait()


def LoadTrace(tracefile):
    with serve_trace(tracefile) as server:
        _open_pending_trace(server)

def get_trace_file_path(args):
    if args.result_dir:
        result_dir = Path(args.result_dir)
        chrome_log_files = []
        ext_suffix = 'json'
        if args.ranks:
            # Search for chrome_trace.json files only in rank directories we care about
            for rank in args.ranks:
                rank_pattern = f"**/rank_{rank}.*/**/chrome_trace.json"
                chrome_log_files.extend([str(json_file) for json_file in result_dir.glob(rank_pattern)])
            if len(chrome_log_files) == 0:
                # If no chrome_trace.json files found, search for chrome_trace.pftrace files
                for rank in args.ranks:
                    rank_pattern = f"**/rank_{rank}.*/**/chrome_trace.pftrace"
                    chrome_log_files.extend([str(json_file) for json_file in result_dir.glob(rank_pattern)])
                ext_suffix = 'pftrace'
        else:
            chrome_log_files.extend([str(json_file) for json_file in result_dir.rglob('chrome_trace.json')])
            if len(chrome_log_files) == 0:
                chrome_log_files.extend([str(json_file) for json_file in result_dir.rglob('chrome_trace.pftrace')])
                ext_suffix = 'pftrace'
        if len(chrome_log_files) == 0:
            print(f'Trace file is missing under {result_dir}')
            exit(1)
        elif len(chrome_log_files) > 1:
            ranks_info = f" for ranks {args.ranks}" if args.ranks else ""
            print(f'Multiple chrome_trace.json files found under {result_dir}{ranks_info}')
            # Save the combined trace inside the result directory so later
            # vtune-lite-view runs can reuse it instead of merging again. The file name
            # encodes the rank filter so different rank subsets get their own
            # cached merge and never collide.
            if args.ranks:
                ranks_suffix = '_ranks_' + '_'.join(str(r) for r in sorted(args.ranks))
            else:
                ranks_suffix = ''
            combined_file = result_dir / f'combined_trace{ranks_suffix}.{ext_suffix}'
            # Reuse an existing merge only if it is at least as new as every
            # input trace; otherwise a stale cache could hide newer data.
            if combined_file.exists():
                combined_mtime = combined_file.stat().st_mtime
                inputs_mtime = max(os.path.getmtime(f) for f in chrome_log_files)
                if combined_mtime >= inputs_mtime:
                    print(f'Reusing existing combined trace file: {combined_file}')
                    return str(combined_file)
                print(f'Combined trace file is stale, re-merging: {combined_file}')
            if ext_suffix == 'pftrace':
                success = MergePerfettoTraces(chrome_log_files, combined_file)
            else:
                success = merge_trace_files(chrome_log_files, combined_file)
            if not success:
                print(f'Failed to merge trace files under {result_dir}')
                exit(1)
            else:
                print(f'Combined trace file created: {combined_file}')
                return str(combined_file)
        else:
            print(f'Using trace file: {chrome_log_files[0]}')
            return str(chrome_log_files[0])
    else:
        if args.trace is None:
            print(f'Trace file is missing')
            exit(1)
        if not os.path.exists(args.trace):
            print(f'Trace file {args.trace} is not found')
            exit(1)
        return args.trace

def get_sorted_metrics_files(metrics_files):
    def extract_number(file_path):
        """Extract number from metrics_X.csv filename"""
        match = re.search(r'metrics_(\d+)\.csv', file_path.name)
        if match:
            try:
                return int(match.group(1))
            except (ValueError, OverflowError) as e:
                print(f'Warning: Could not parse number in {file_path.name}: {e}')
                return 0
        return 0
    
    return sorted(metrics_files, key=extract_number)

def get_metrics_files_paths(args):
    if args.result_dir:
        result_dir = Path(args.result_dir)
        metrics_files = list(result_dir.rglob('metrics/metrics_*.csv'))
        print(f'Found {len(metrics_files)} : {metrics_files}')
        sorted_metrics_files = get_sorted_metrics_files(metrics_files)
        return sorted_metrics_files
    else:
        return [Path(args.metrics)] if args.metrics else []

def _run_metrics(args, apm, metrics_file, trace_file_path, trace_route, eustall):
    apm.require_dependencies()
    if bool(args.certificate) != bool(args.key):
        raise ValueError("Supply both --certificate and --key for HTTPS metrics")
    if args.dashboard:
        from vtune_lite_tools import perfdashboard
        with ExitStack() as servers:
            directory = servers.enter_context(metrics_access.private_directory())
            proc = perfdashboard.start_server_process(
                metrics_file, trace=trace_file_path, eustall=eustall, trace_route=trace_route,
                directory=directory, certificate=args.certificate, tls_key=args.key)
            if proc is None:
                return 1
            servers.callback(perfdashboard.stop_owned_process, proc)
            status = perfdashboard.wait_for_exit(proc)
            return 0 if status in (-signal.SIGINT, 128 + signal.SIGINT) else status

    options = ['-n', str(args.numtopstalls)] if eustall else ['-f', str(args.config)]
    options.append('-q')  # HTTPS metrics, with same-port redirects for legacy HTTP links.
    if args.certificate:
        options.extend(['--certificate', args.certificate, '--key', args.key])
    if args.result_dir:
        options.extend(['--result-dir', str(args.result_dir)])
    else:
        options.append(str(metrics_file))
    return apm.main(apm.ParseArguments(options), trace_route=trace_route)


def _dashboard_install_hint():
    scripts = Path(__file__).resolve().parents[1]
    manifest = scripts.parent / "requirements.txt"
    if scripts.name == "scripts" and manifest.is_file():
        return f'python -m pip install -r "{manifest}"'
    return 'python -m pip install "pandas>=2.2.1" "matplotlib>=3.8.0" "bokeh>=3.9" "cryptography>=41"'


def main():
    args = ParseArguments();
    if args.enable_cert_renewal:
        from vtune_lite_tools.perfmetrics import metrics_certificate
        try:
            with metrics_certificate(enroll=True) as (cert, _):
                print(f"Automatic renewal enabled for {cert}", flush=True)
        except (ValueError, OSError, ImportError) as error:
            print(f"Cannot enable certificate renewal: {error}", file=sys.stderr)
            return 1
        if not (args.result_dir or args.trace):
            return 0

    if args.dashboard or (args.metrics and not args.certificate):
        try:
            from vtune_lite_tools import perfmetrics
            if args.dashboard:
                import_module("vtune_lite_tools.perfdashboard")
                perfmetrics.require_dependencies()
            if not args.certificate:
                perfmetrics.require_certificate_dependency()
        except ImportError as error:
            mode = "--dashboard" if args.dashboard else "HTTPS metrics"
            print(f"Cannot start {mode} with {sys.executable}: {error}.\n"
                  "In a Python 3.11+ virtual environment, run:\n"
                  f"  {_dashboard_install_hint()}\n"
                  "Then run the viewer with that environment's Python.",
                  file=sys.stderr)
            return 1

    trace_file_path = get_trace_file_path(args)
    metrics_files_paths = get_metrics_files_paths(args)
    eustall = False
    if metrics_files_paths:
        for metrics_file in metrics_files_paths:
            if not metrics_file.exists():
                print(f'Metrics file {metrics_file} is not found')
                return 1

        # Classify the first file from the label line that opens its first block. All
        # three collectors write blocks and all three are comma-separated, so the
        # discriminator is the label itself: stall sampling names the kernel and the two
        # values that identify it, while the query and time-based collectors name the
        # kernel and its instance. vtune-lite-perfmetrics tells them apart for its own
        # reading, so ask it rather than keeping a second copy of the format here.
        first_metrics_file = metrics_files_paths[0]
        from vtune_lite_tools import perfmetrics as apm
        if not (args.dashboard or args.metrics or args.certificate):
            try:
                apm.require_certificate_dependency()
            except ImportError as error:
                print(f"Cannot start HTTPS metrics with {sys.executable}: {error}", file=sys.stderr)
                return 1
        kind = None
        with first_metrics_file.open('r') as fp:
            for line in fp:
                kind = apm.ClassifyHeaderRow(line)
                if (kind is not None):
                    break
                if ((line.strip() == '') or ('=== Device' in line)):
                    continue    # blank lines and the device banner precede the header
                break           # first non-blank, non-banner line is not a header

        if (kind is None):
            print(apm.PreSplitFormatError(first_metrics_file)
                  or f'Metrics file {first_metrics_file} does not have a recognizable metrics header')
            return 1

        eustall = (kind == 'stall')

        if not args.dashboard and not eustall:
            # OA metrics select their view with a config file; stall data does not
            if args.config is None:
                print(f'Config file is missing')
                return 1
            if not os.path.exists(args.config):
                print(f'Config file {args.config} is not found')
                return 1

    else:
        if (args.config is not None):
            print(f'Metrics file is missing')
            return 1

    # validate trace file
    is_perfetto = trace_file_path.endswith(".pftrace")
    fsize = os.stat(trace_file_path).st_size
    if (fsize != 0):
        # Perfetto protobuf is binary and self-terminating; skip the JSON
        # validity check and closing-tag repair (those are JSON-only).
        # ui.perfetto.dev auto-detects the protobuf format.
        if (is_perfetto == False):
            valid = True
            with open(trace_file_path, 'r') as fp:
                try:
                    data = json.load(fp)
                    del data
                    gc.collect()
                except Exception:
                    valid = False
            if (valid == False):
                # trace file may not be closely closed
                # Try to add closing tags
                with open(trace_file_path, 'a') as fp:
                    try:
                        fp.write("\n]\n}\n")
                    except Exception:
                        # give up
                        print("Failed to add closing tags to trace file " + trace_file_path)
                        return 1
                # read the file again
                rollback = False
                with open(trace_file_path, 'r') as fp:
                    try:
                        data = json.load(fp)
                        del data
                        gc.collect()
                    except Exception:
                        # give up, but need to roll back the changes made to the file
                        rollback = True
                if (rollback == True):
                    with open(trace_file_path, 'a') as fp:
                        try:
                            fp.truncate(fsize)
                        except Exception:
                            print("Failed to rollback the changes to trace file " + trace_file_path)
                    print("Trace file " + trace_file_path + " is invalid")
                    return 1
                else:
                    print("Trace file " + trace_file_path + " is modified with proper closing tags added")
    else:
        print("Trace file " + trace_file_path + " is empty")
        return 1

    try:
        if not metrics_files_paths:
            LoadTrace(trace_file_path)
            return
        if args.dashboard and len(metrics_files_paths) > 1:
            print("--dashboard option is not supported with multi metrics files in a result directory")
            return 1
        with serve_trace(trace_file_path) as server:
            try:
                status = _run_metrics(args, apm, first_metrics_file, trace_file_path,
                                      server.trace_path, eustall)
            except (OSError, ValueError, ImportError) as error:
                print(f"Error: {error}")
                status = 1
            if status:
                print("Metrics unavailable; viewing trace without metrics.")
                _open_pending_trace(server)
            return status
    except (OSError, ValueError) as error:
        print(f"Error: {error}")
        return 1
    except KeyboardInterrupt:
        print("\nStopping metrics server.")
        return 0

if __name__ == '__main__':
    sys.exit(main())
