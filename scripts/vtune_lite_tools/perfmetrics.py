#==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

from __future__ import annotations

import os
import io
import csv
import hashlib
import socket
import ssl
import stat
import sys
import re
import shlex
import shutil
import subprocess
import argparse
import tempfile
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone

# pandas and matplotlib are needed for the analysis, not for importing this module
# or for --help: a missing one is reported when the analysis starts
# (require_dependencies), so vtune-lite-view can import this module for the CSV
# header classification without them.
try:
    import pandas as pd
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages as pdf
except ModuleNotFoundError as _error:
    pd = plt = pdf = None
    _MISSING_DEPENDENCY = _error
else:
    _MISSING_DEPENDENCY = None


def require_dependencies():
    """Raise ModuleNotFoundError, naming the package, when pandas or matplotlib
    is not installed."""
    if _MISSING_DEPENDENCY is not None:
        raise ModuleNotFoundError(
            f"metric analysis needs the Python package '{_MISSING_DEPENDENCY.name}' "
            "(install python3-pandas and python3-matplotlib)",
            name=_MISSING_DEPENDENCY.name) from _MISSING_DEPENDENCY

def require_certificate_dependency():
    try:
        from cryptography import x509
    except ImportError as error:
        raise ImportError("Managed HTTPS certificates need cryptography >= 41; install it in the viewer's "
                          "Python environment or supply --certificate and --key.") from error


from itertools import islice

from http.server import HTTPServer, ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import unquote
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Union

@dataclass
class DeviceInfo:
    """One device's metric table: which file holds it and which lines of that file."""
    device_id: int
    metrics_file: Path
    header_line: int
    kind: str                                           # what ClassifyHeaderRow made of the header row
    last_line: Optional[int] = field(default = None)    # None means "to the end of the file"

    def __post_init__(self):
        if not (self.metrics_file.exists() and
                self.metrics_file.is_file() and
                self.metrics_file.stat().st_size > 0):
            raise ValueError(
                f"DeviceInfo for device {self.device_id}: "
                f"File '{self.metrics_file}' does not exist, is not a file, or is empty"
        )

    def get_device_data(self) -> Optional[pd.DataFrame]:
        """Read the device's metric table into a DataFrame."""
        try:
            return ReadMetricFrame(self.metrics_file, self.header_line, self.last_line, self.kind,
                                   self.device_id)
        except Exception as e:
            print(f"Error reading device file {self.metrics_file}: {e}")
            return None

    def _print_data_from_df(self, df, of):
        """Print the device's metrics and kernels to of."""
        if (self.kind != "stall"):
            for m in df.columns.values.tolist():
                if (m == 'Kernel'):
                    continue
                print("        " + m, file = of)
                if (m == 'StreamMarker'):
                    break

            kernel_and_instances = dict()
            kernel = ""
            for index, row in df.iterrows():
                if (pd.isna(row['Kernel']) == True):
                    if kernel in kernel_and_instances:
                        kernel_and_instances[kernel] = kernel_and_instances[kernel] + 1
                    else:
                        if (kernel != ""):
                            kernel_and_instances[kernel] = 1

                    kernel = ""	# reset kernel name to empty
                else:
                    if (kernel == ""):
                        kernel = row['Kernel']

            print("    Kernel, Number of Instances", file = of)
            for kernel, instances in kernel_and_instances.items():
                print("        \"" + kernel + "\", " + str(instances), file = of)
        else:
            for m in df.columns.values.tolist():
                if (m in STALL_INFO_COLUMNS):   # describes the instruction, not a metric
                    continue
                print("        " + m, file = of)

            # By identity, so same-named kernels are separate entries; -k takes the
            # quoted name.
            kernels = []
            for kernel, pid, kernelid, start, stop in KernelRanges(df):
                if ((kernel, pid, kernelid) not in kernels):
                    kernels.append((kernel, pid, kernelid))

            print("    Kernel, Pid, KernelId", file = of)
            for kernel, pid, kernelid in kernels:
                print("        \"" + str(kernel) + "\", " + str(pid) + ", " + str(kernelid), file = of)

    def print_data(self, of):
        df = self.get_device_data()
        print("Device " + str(self.device_id), file=of)
        if df is None:
            print(f"    No data available for device {self.device_id}", file=of)
            return

        print("    Metric", file = of)
        self._print_data_from_df(df, of)

@dataclass
class MetricsInfo:
    """Database containing global info and all devices information."""
    input_path: Union[Path, str]
    is_result_directory: bool
    is_eustall: bool = field(init=False, default=False)
    devices: Dict[int, DeviceInfo] = field(init=False, default_factory=dict)

    def __post_init__(self):
        self._validate_input()
        self._init_devices()
        self._init_is_eustall()

    def _init_is_eustall(self):
        """Whether the lowest-numbered device's table is a stall table."""
        if not self.devices:
            return

        self.is_eustall = (self.devices[min(self.devices)].kind == "stall")

    def _init_devices(self):
        if self.is_result_directory:
            self._init_devices_from_directory()
        else:
            self._init_devices_from_single_file()

    def _init_devices_from_directory(self):
        """For result_directory mode, find metrics/metrics_<device>.csv files."""
        filename_pattern = re.compile(r'^metrics_(\d+)\.csv$')

        for metrics_file in sorted(self.input_path.rglob('metrics/metrics_*.csv')):
            match = filename_pattern.match(metrics_file.name)
            if match and metrics_file.stat().st_size > 0:
                try:
                    device_id = int(match.group(1))
                except (ValueError, OverflowError) as e:
                    print(f"Warning: Invalid device ID in {metrics_file.name}: {e}")
                    continue
                # One device per file, named by the file; its table runs to the end.
                header_line, kind = ScanFirstHeader(metrics_file)
                if kind is None:
                    print(PreSplitFormatError(metrics_file) or f"Warning: No metrics table found in {metrics_file}")
                    continue
                self.devices[device_id] = DeviceInfo(device_id=device_id,
                                                     metrics_file=metrics_file,
                                                     header_line=header_line,
                                                     kind=kind)
        if not self.devices:
            print(f"Warning: No valid metrics files found in directory {self.input_path}")

    def _init_devices_from_single_file(self):
        """Find the devices in a single metrics file."""
        for device_id, header_line, last_line, kind in ScanDeviceSections(self.input_path):
            self.devices[device_id] = DeviceInfo(device_id=device_id,
                                                 metrics_file=self.input_path,
                                                 header_line=header_line,
                                                 last_line=last_line,
                                                 kind=kind)
        if not self.devices:
            message = PreSplitFormatError(self.input_path)
            if message is not None:
                print(f"Error: {message}", file = sys.stderr)

    def _validate_input(self):
        if isinstance(self.input_path, str):
            self.input_path = Path(self.input_path).resolve()
        elif isinstance(self.input_path, Path):
            self.input_path = self.input_path.resolve()
        else:
            raise TypeError(f"input_path must be a Path object or string, got {type(self.input_path).__name__}")

        if not isinstance(self.is_result_directory, bool):
            raise TypeError(f"is_result_directory must be a boolean, got {type(self.is_result_directory).__name__}")

        if not self.input_path.exists():
            raise FileNotFoundError(f"Input path '{self.input_path}' does not exist.")

        if self.is_result_directory:
            if not self.input_path.is_dir():
                raise NotADirectoryError(f"'{self.input_path}' is not a directory")
        else:
            if not self.input_path.is_file():
                raise FileNotFoundError(f"'{self.input_path}' is not a file")
            if self.input_path.stat().st_size == 0:
                raise ValueError(f"File '{self.input_path}' is empty")

    def get_device(self, device_id: int) -> Optional[DeviceInfo]:
        """Get device info by ID."""
        return self.devices.get(device_id)

    def get_device_ids(self) -> List[int]:
        """Get sorted list of all device IDs."""
        return sorted(self.devices.keys())

    def print_data(self, output=None):
        of = sys.stdout
        if (output is not None):
            of = open(output, "w")
        for device_id in self.get_device_ids():
            self.devices[device_id].print_data(of)
        if (output is not None):
            of.close()

class ReadOptionsFromFile(argparse.Action):
    def __call__ (self, parser, namespace, values, option_string = None):
        if getattr(namespace, "_reading_options_file", False):
            parser.error("an options file cannot contain -f/--config")
        inputfile = vars(namespace)['input']    # save the input file argument
        # Opened here, after the check above, so a nested -f naming a FIFO cannot block.
        try:
            f = sys.stdin if values == '-' else open(values, 'r')
        except OSError as e:
            parser.error(f"can't open '{values}': {e}")
        with f:
            try:
                options = shlex.split(f.read().strip())
            except ValueError as e:     # e.g. an unbalanced quote
                parser.error(f"cannot parse options file {values}: {e}")
            options.append("dummyinput")    # parse_args() requires an input file
            namespace._reading_options_file = True
            try:
                parser.parse_args(options, namespace)
            finally:
                del namespace._reading_options_file
            vars(namespace)['input'] = inputfile # restore input file

def ParseArguments(argv):
    argparser = argparse.ArgumentParser(description = "GPU Kernel Performance Hardware Metrics Analyzer")
    argparser.add_argument('-l', '--list', action = 'store_true', help = "list devices, metrics and kernels in the input performance metric data file")
    argparser.add_argument('-d', '--device', type = int, default = 0, help = "GPU device (device 0 by default)")
    argparser.add_argument('-k', '--kernel', help = "kernel name, with shape for query or time-based data, all kernels if this option is not specified")
    argparser.add_argument('-i', '--instance', type = int, default = 1, help = "kernel instance. all instances if < 1 (1 or the first instance by default)")
    argparser.add_argument('-m', '--metrics', action = 'append', help = "list of comma-separated metric names")
    argparser.add_argument('-b', '--throughput', action = 'append', help = "list of comma-separated metric names for throughput")
    argparser.add_argument('-o', '--output', help = "output file in text format if -l is present, PDF format regardless of file extension if -k is not present or if instance < 1")
    argparser.add_argument('-p', '--https', action = 'store_true', help = "start the HTTPS server for per-kernel metrics links")
    argparser.add_argument('-q', '--http', action='store_true',
                           help="redirect HTTP links to HTTPS on the same localhost port")
    argparser.add_argument('-c', '--certificate', help = "certificate file for https server")
    argparser.add_argument('-e', '--key', help = "private key file for https server")
    argparser.add_argument('-n', '--numtopstalls', type = int, default = 10, help = "number of top most expensive stalls of each type to report for stall analysis(10 default, -1 unlimited)")
    argparser.add_argument('-r', '--report', help = "stall analysis report in plain text")
    argparser.add_argument('-y', '--ylabel', action = 'append', help = "label for Y axis")
    argparser.add_argument('-x', '--xlabel', default = "Time(in sampling intervals)", help = "label for X axis (defaut is \"Time(in sampling intervals)\")")
    argparser.add_argument('-t', '--title', default = "Performance Metrics", help = "performance metric plot title")
    argparser.add_argument('-f', '--config', action = ReadOptionsFromFile, help = "read command options from file")
    argparser.add_argument('--result-dir', action = 'store_true', help = "Process metrics from structured result directory instead of single CSV file")
    argparser.add_argument('input', help = 'hardware performance metric data file in .csv format generated by vtune-lite -k/--stall-sampling')

    return argparser.parse_args(argv)

# A metric report is split in two tables joined by key columns: the metrics file has one
# flat table led by the key, and its kernel info file (KernelInfoPath) a row per kernel:
#     metrics                              kernel info
#     Pid,KernelId,Source,...              Pid,KernelId,Kernel      stall sampling
#     GlobalInstanceId, KernelInfoId, ...  KernelInfoId, Kernel     query, time-based
# (a query table has a row per sub-device, and a SubDeviceId column after the key only
# if there is more than one). For query and time-based sampling the kernel info row has
# the kernel's full name (one row per kernel and launch shape). Headers are compared
# field by field, ignoring spacing (NormalizeFields).

# A stall kernel's identity, its kernel info row, copied onto its rows. Pid and KernelId
# also name the kernel's <device>.<pid>.<kernel id>.asm file.
STALL_IDENTITY_COLUMNS = ["Kernel", "Pid", "KernelId"]
# The instruction columns the stall report reads.
STALL_REQUIRED_COLUMNS = ["Source", "Offset", "Instruction", "Dependency"]

# The first column of a query or time-based kernel info file's header.
TIMED_KERNEL_INFO_FIRST_COLUMN = "KernelInfoId"

# The key columns leading a split metrics table, and the stall one's first non-key column.
STALL_KEY_COLUMNS = STALL_IDENTITY_COLUMNS[1:]
# A stall kernel info file's header: the key, then the kernel name, as for the timed ones.
STALL_KERNEL_INFO_COLUMNS = STALL_KEY_COLUMNS + ["Kernel"]
TIMED_KEY_COLUMNS = ["GlobalInstanceId", "KernelInfoId"]
STALL_FIRST_COLUMN = "Source"

# Stall columns that are not metrics; every column after Dependency is one.
STALL_INFO_COLUMNS = STALL_IDENTITY_COLUMNS + ["Source", "Offset", "Instruction", "Dependency"]

# What vtune-lite writes for an unresolved source or dependency list, and for an
# instruction it could not disassemble.
NOT_AVAILABLE = "NA"
UNKNOWN_INSTRUCTION = "unknown"

def NormalizeFields(fields):
    """Fields stripped of surrounding whitespace; applied once per row, before any comparison."""
    return [f.strip() for f in fields]

def ClassifyHeaderRow(row):
    """The kind of metrics table a header line opens: "stall", "time" or None."""
    return SplitHeaderKind(NormalizeFields(next(csv.reader([row], skipinitialspace = True), [])))

def SplitHeaderKind(fields):
    """The kind of metrics table the normalized fields head: "stall", "time" or None."""
    if (fields[0 : len(STALL_KEY_COLUMNS) + 1] == STALL_KEY_COLUMNS + [STALL_FIRST_COLUMN]):
        return "stall"
    if ((len(fields) > len(TIMED_KEY_COLUMNS))
            and (fields[0 : len(TIMED_KEY_COLUMNS)] == TIMED_KEY_COLUMNS)):
        return "time"

    return None

# The key columns of the one-file report earlier vtune-lite versions wrote, the kernel
# name in every metrics section; this version does not read it (PreSplitFormatError).
PRE_SPLIT_KEY_COLUMNS = (["Kernel", "Pid", "KernelId"], ["Kernel", "GlobalInstanceId"])

def PreSplitFormatError(inputfile):
    """A message saying why inputfile cannot be read if it is a report of an earlier
    vtune-lite, which had no separate kernel info file, else None."""
    try:
        with open(inputfile, "r", newline = "") as f:
            for fields in csv.reader(f, skipinitialspace = True):
                fields = NormalizeFields(fields)
                if (SplitHeaderKind(fields) is not None):
                    return None
                if any(fields[0 : len(key)] == key for key in PRE_SPLIT_KEY_COLUMNS):
                    return (f"{inputfile} was written by an earlier vtune-lite, in the format with "
                            "the kernel names in the metrics file. This version reads only "
                            "reports split into a metrics and a kernel info file: collect "
                            "the profile again with this vtune-lite.")
    except (OSError, UnicodeDecodeError, csv.Error):
        pass
    return None

def KernelInfoPath(metrics_path):
    """The kernel info file beside a metrics file: the last "metrics" in its name becomes "kernelinfo".

    metrics_0.csv, metrics.csv and <log>.metrics.<pid>.<ext> are what vtune-lite writes.
    """
    path = Path(metrics_path)
    head, sep, tail = path.name.rpartition("metrics")
    if (sep == ""):
        return None

    return path.with_name(head + "kernelinfo" + tail)

def KernelInfoKey(kind, info_row):
    """The key of a kernel info row: Pid, KernelId for stall sampling, else KernelInfoId."""
    return tuple(info_row[0:2]) if (kind == "stall") else (info_row[0],)

def MetricsRowKey(kind, row):
    """The kernel info key of a metrics row (see KernelInfoKey)."""
    return tuple(row[0:2]) if (kind == "stall") else (row[1],)

def BannerDevice(line, current = 0):
    """The device N of a legacy "=== Device #N Metrics ===" banner line, or None if it is not one.

    A banner whose number does not parse is device current, the device of the section
    before it, with a warning. The metrics and the kernel info reader both pass theirs,
    so they agree on it.
    """
    if (("=== Device" not in line) or ("Metrics ===" not in line)):
        return None

    for word in line.split():
        if (word.startswith('#')):
            try:
                return int(word[1:])
            except ValueError:
                print(f"Warning: Could not parse device ID from '{word}'")
                return current

    return 0

def ReadKernelInfo(metrics_path, device, kind = "stall"):
    """Map each key (KernelInfoKey) in the kernel info file beside metrics_path to its row.

    Kernel names and keys are device specific: a legacy file holds one banner section per
    device, and device picks the section. A file with no banner (one file per device) is
    the one section for any device. Returns None if the file or the device is missing.
    """
    path = KernelInfoPath(metrics_path)
    if ((path is None) or (not path.is_file())):
        return None

    sections = {}		# device (None before any banner) to its key-to-name map
    names = sections.setdefault(None, {})
    current = 0		# the device of an unparsable banner, as in ScanDeviceSections
    with open(path, "r", newline = "") as f:
        for line in f:
            banner = BannerDevice(line, current)
            if (banner is not None):
                current = banner
                names = sections.setdefault(banner, {})
                continue
            for fields in csv.reader([line], skipinitialspace = True):
                fields = NormalizeFields(fields)
                # A stall row is Pid,KernelId,Kernel; a timed one KernelInfoId, Kernel.
                # The headers are skipped.
                if ((len(fields) < (3 if (kind == "stall") else 2))
                        or (fields == STALL_KERNEL_INFO_COLUMNS)
                        or (fields[0] == TIMED_KERNEL_INFO_FIRST_COLUMN)):
                    continue
                names[KernelInfoKey(kind, fields)] = fields

    # A legacy file has its device's section; a file with no banner, its rows before any.
    return sections.get(device) or sections[None] or None

def ReadSplitRows(inputfile, header, last, kind, device):
    """Read one device's metrics table, lines header to last, into [(columns, rows)].

    The kernel's name, from device's section of the kernel info file, leads every row and
    "Kernel" the columns. For a query or time-based table the name is the full one in the
    kernel info row and KernelInfoId is dropped, leaving the columns
    Kernel, GlobalInstanceId, ...
    A repeated header with other columns (query's optional SubDeviceId) starts a new chunk.
    """
    infos = ReadKernelInfo(inputfile, device, kind)
    if (infos is None):
        print(f"Warning: No kernel info for device {device} of {inputfile}, kernel names are unknown")
        infos = {}

    def Name(fields):
        info = infos.get(MetricsRowKey(kind, fields))
        if (info is None):
            return "unknown"
        return info[2] if (kind == "stall") else info[1]

    def Kept(fields):
        """The fields of a header or row the frame keeps: all but KernelInfoId of a timed one."""
        return fields if (kind == "stall") else fields[0:1] + fields[2:]

    chunks = []
    header_fields = None
    with open(inputfile, "r", newline = "") as f:
        # Sliced lazily by line, since the table is bounded by line numbers. The csv
        # module handles the quoted cells, which contain commas; skipinitialspace lets
        # the ", " delimiter through.
        for fields in csv.reader(islice(f, header, last), skipinitialspace = True):
            if (len(fields) == 0):
                continue
            fields = NormalizeFields(fields)
            if (SplitHeaderKind(fields) is not None):
                if (fields != header_fields):
                    header_fields = fields
                    chunks.append((["Kernel"] + Kept(fields), []))
                continue
            # Wrong-width lines are skipped.
            if ((header_fields is not None) and (len(fields) == len(header_fields))):
                chunks[-1][1].append([Name(fields)] + Kept(fields))

    return chunks

def ScanFirstHeader(inputfile):
    """(line, kind) of the first metrics table header of a one-device file, or (None, None)."""
    with open(inputfile, "r") as f:
        for linenum, row in enumerate(f):
            kind = ClassifyHeaderRow(row)
            if (kind is not None):
                return linenum, kind

    return None, None

def ScanDeviceSections(inputfile):
    """Locate every device's metric table in a metrics file.

    Returns a list of (device, header, last, kind): header is the 0-based line of the
    device's first table header, last the line after its table (None for the end of the
    file), and kind ClassifyHeaderRow's. A device with no table header is left out.
    """
    sections = []
    device = 0		# a file with no banner at all is one unnamed device
    header = None
    kind = None
    linenum = 0

    with open(inputfile, "r") as f:
        for row in f:
            banner = BannerDevice(row, device)
            if (banner is not None):
                if (header is not None):	# the banner ends the section before it
                    sections.append((device, header, linenum, kind))
                    header = None
                    kind = None
                device = banner
            elif (header is None):
                kind = ClassifyHeaderRow(row)
                if (kind is not None):
                    header = linenum
            linenum += 1

    if (header is not None):
        sections.append((device, header, None, kind))

    return sections

def UniqueColumns(columns, inputfile):
    """Check that no column name in a metric table repeats.

    columns: the table's column names, Kernel included.
    inputfile: the CSV path, used only in the warning.
    Returns True if every name is unique. Otherwise prints a "Skipping a metric table
    with repeated column names" warning and returns False; ReadSplitStallFrame and
    ReadSplitTimedFrame then return an empty DataFrame for the table.
    """
    if (len(set(columns)) == len(columns)):
        return True
    print(f"Warning: Skipping a metric table with repeated column names in {inputfile}.")
    return False

def StallFrame(rows, columns):
    """A stall frame of rows, columns being the identity columns then the table's."""
    df = pd.DataFrame(rows, columns = columns)

    # The counts to integers; the text columns stay strings, "NA" included.
    numeric = ["Pid", "KernelId"]
    if ("Dependency" in columns):
        numeric += columns[columns.index("Dependency") + 1:]
    for column in numeric:
        df[column] = pd.to_numeric(df[column], errors = "coerce").fillna(0).astype("int64")

    return df

def ConcatFrames(frames):
    """The frames as one, or an empty frame if there are none."""
    if (len(frames) == 0):
        return pd.DataFrame()

    return pd.concat(frames, ignore_index = True, sort = False)

def ReadSplitStallFrame(inputfile, header, last, device):
    """Read one device's stall table into one frame, Kernel, Pid and KernelId leading each row.

    An empty frame, with a warning, if a header repeats a column name or lacks one of
    STALL_REQUIRED_COLUMNS.
    """
    chunks = ReadSplitRows(inputfile, header, last, "stall", device)
    for columns, rows in chunks:
        if (not UniqueColumns(columns, inputfile)):
            return pd.DataFrame()
        missing = [c for c in STALL_REQUIRED_COLUMNS if c not in columns]
        if (len(missing) > 0):
            print(f"Warning: Skipping a stall table without {', '.join(missing)} in {inputfile}.")
            return pd.DataFrame()

    return ConcatFrames([StallFrame(rows, columns) for columns, rows in chunks])

def TimedFrame(rows, columns):
    """A query or time-based frame of rows; everything but Kernel to numbers."""
    df = pd.DataFrame(rows, columns = columns)
    for column in df.columns:
        if (column != "Kernel"):
            df[column] = pd.to_numeric(df[column], errors = "coerce")

    return df

def ReadSplitTimedFrame(inputfile, header, last, device):
    """Read one device's query or time-based table into one frame.

    The columns are Kernel, GlobalInstanceId, then the table's; each instance is ended by
    an all-NaN row. An empty frame, with a warning, if a header repeats a column name.
    """
    chunks = ReadSplitRows(inputfile, header, last, "time", device)
    frames = []
    for columns, rows in chunks:
        if (not UniqueColumns(columns, inputfile)):
            return pd.DataFrame()
        ended = []
        for index, row in enumerate(rows):
            if ((index > 0) and (row[1] != rows[index - 1][1])):	# row[1] is the key
                ended.append([float("nan")] * len(columns))
            ended.append(row)
        if (len(ended) > 0):
            ended.append([float("nan")] * len(columns))
        frames.append(TimedFrame(ended, columns))

    return ConcatFrames(frames)

def ReadMetricFrame(inputfile, header, last, kind, device):
    """Read device's metric table, lines header to last.

    device (ScanDeviceSections') picks the device's section of a legacy kernel info file.
    """
    if (kind == "stall"):
        return ReadSplitStallFrame(inputfile, header, last, device)

    return ReadSplitTimedFrame(inputfile, header, last, device)

def StallColumns(df):
    """The stall count columns: those after Dependency, except Active[Events]."""
    cols = list(df.columns)
    if ("Dependency" not in cols):
        return []

    return [c for c in cols[cols.index("Dependency") + 1:] if c != "Active[Events]"]

def NonZeroStallRows(df, stalls):
    """Drop the rows in which no stall of any type was sampled."""
    if (len(stalls) == 0):
        return df.iloc[0:0]

    return df[(df[stalls] != 0).any(axis = 1)]

def KernelRanges(df):
    """Split the frame into (kernel, pid, kernelid, start, stop) ranges, one per kernel.

    A change of any of the three identity columns ends a range, so same-named kernels
    stay apart. start/stop are positions for iloc.
    """
    # an empty frame has no columns
    if (not set(STALL_IDENTITY_COLUMNS).issubset(df.columns)):
        return []

    ranges = []
    identity = None
    start = 0
    for index, row in enumerate(zip(df['Kernel'], df['Pid'], df['KernelId'])):
        if (identity is None):
            identity = row
            start = index
        else:
            if (identity != row):
                ranges.append(identity + (start, index))
                identity = row
                start = index

    # don't forget the last kernel
    if (identity is not None):
        ranges.append(identity + (start, df.shape[0]))

    return ranges

def StallKernelLabel(kernel, pid, kernelid):
    """How a stall report names a kernel; pid and kernel id also name its .asm file."""
    return str(kernel) + " (pid " + str(pid) + ", kernel id " + str(kernelid) + ")"

DEPENDENCY_SEPARATOR = " | "
# One producer, as FormatDependencies() in src/levelzero/ze_metrics.h writes it:
# "0x<offset> (<source>)[: <text>]", joined by DEPENDENCY_SEPARATOR.
DEPENDENCY_ENTRY = re.compile(r"^(0x[0-9a-fA-F]+)(?:\s+\(([^)]*)\))?(?::\s(.*))?$")

def ParseDependency(cell):
    """Split a Dependency cell into (offset, source, text) producers.

    Missing parts are None; an unrecognized entry is kept as (None, None, entry).
    """
    producers = []
    if ((cell is None) or (cell == "") or (cell == NOT_AVAILABLE)):
        return producers

    for entry in cell.split(DEPENDENCY_SEPARATOR):
        entry = entry.strip()
        if (entry == ""):
            continue
        m = DEPENDENCY_ENTRY.match(entry)
        if (m is None):
            producers.append((None, None, entry))
        else:
            producers.append((m.group(1), m.group(2), m.group(3)))

    return producers

def FormatStallInstruction(offset, source, text, indent, missing = "<no disassembly available>"):
    """One instruction of a stall report: offset, text and source."""
    if ((text is None) or (text == "") or (text == UNKNOWN_INSTRUCTION)):
        text = missing

    line = indent
    if ((offset is not None) and (offset != "")):
        line += str(offset) + ": "
    line += text + "\n"

    if ((source is not None) and (source != "") and (source != NOT_AVAILABLE)):
        line += indent + "Source: " + source + "\n"

    return line

def BuildStallReport(label, args, stalldf, stalls):
    """Report a kernel's most expensive stalls and the instructions they wait on.

    The instructions, sources and producers all come from the metrics file. label is
    StallKernelLabel's.
    """
    report = "Kernel: " + label + "\n"
    if (args.numtopstalls >= 0):
        report += "\nReport of Top " + str(args.numtopstalls) + " Stalls of Each Type\n"
    else:
        report += "\nReport of Stalls of Each Type\n"

    totals = []
    for t in stalls:
        total = int(stalldf[t].sum())
        if (total > 0):
            totals.append((t, total))

    report += "***********************************************************************************************\n"
    report += "Stall events by type: \n"
    if (len(totals) == 0):
        report += "  none\n"
    else:
        for t, total in sorted(totals, key = lambda e: e[1], reverse = True):
            report += "  " + t + ": " + str(total) + "\n"

    if ((stalldf["Instruction"] == UNKNOWN_INSTRUCTION).any()):
        report += "\nSome instructions could not be disassembled and are reported by offset only.\n"

    # one section per stall type, in the order the metrics file lists them
    for t in stalls:
        df = stalldf[stalldf[t] > 0]    # drop 0s
        if (df.shape[0] == 0):  # zero stalls of this type. move to the next one
            continue

        # Offset breaks ties, for a stable order.
        df = df.sort_values(by = [t, "Offset"], ascending = [False, True])

        report += "***********************************************************************************************\n"
        report += t.split("Stall")[0] + " Stalls: \n"

        num_stalls_reported = 0
        for index, row in df.iterrows():
            if ((args.numtopstalls >= 0) and (num_stalls_reported >= args.numtopstalls)):
                break

            report += "\nInstruction\n"
            report += FormatStallInstruction(row["Offset"], row["Source"], row["Instruction"], "  ")
            report += "  " + t + ": " + str(row[t])
            if ("Active[Events]" in row.index):
                report += "   (Active[Events]: " + str(row["Active[Events]"]) + ")"
            report += "\n"

            producers = ParseDependency(row["Dependency"])
            if (len(producers) == 0):
                report += "is stalled (no dependency information)\n"
            else:
                report += "is stalled potentially by\n"
                for offset, source, text in producers:
                    report += "  instruction\n"
                    report += FormatStallInstruction(offset, source, text, "    ", missing = "<instruction not available>")

            num_stalls_reported = num_stalls_reported + 1

    report += "===============================================================================================\n"
    return report

def WriteOutStallReport(report, p): # p is PDF object
    if (p is None): # p should already be created, but just in case
        return  # do nothing

    lines = report.split('\n')
    page = ""
    num = 0
    page_size = 48  # number of lines per page
    line_width = 160 # number of characters per line
    font_size = 4
    for line in lines:
        if (len(line) == 0):    # empty line
            line = "\n"
        s = 0
        while (len(line[s:]) > line_width):
            page += line[s:s + line_width]
            page += '\n'
            num += 1
            if (num == page_size):
                fig = plt.figure()
                plt.axis('off')
                page = page.replace('$', r'\$')  # escape '$'
                plt.text(0.0, 0.0, page, fontsize = font_size, ha = 'left', wrap = True)
                fig.savefig(p, format = 'pdf')
                plt.close(fig) # close figure
                page = ""  # reset for next page
                num = 0
            s += line_width
        if (s < len(line)):
            page += line[s:]
            page += '\n'
            num += 1
            if (num == page_size):
                fig = plt.figure()
                plt.axis('off')
                page = page.replace('$', r'\$')
                plt.text(0.0, 0.0, page, fontsize = font_size, ha = 'left', wrap = True)
                fig.savefig(p, format = 'pdf')
                plt.close(fig) # close figure
                page = ""  # reset for next page
                num = 0

    # don't forget the last page
    if (num != 0):
        fig = plt.figure()
        plt.axis('off')
        page = page.replace('$', r'\$')
        plt.text(0.0, 0.0, page, fontsize = font_size, ha = 'left', wrap = True)
        fig.savefig(p, format = 'pdf')
        plt.close(fig) # close figure

    return

def PlotStallChart(args, kernel, df2, stalls, p):
    """Chart the stall counts of one kernel, splitting a long kernel over pages.

    Creates the PDF on first use if p is None, and returns it either way.
    """
    ins_per_page = 100  # number of instructions to chart per page

    xlabels = []
    xticks = []
    for i, offset in enumerate(df2["Offset"]):
        xlabels.append(offset)
        xticks.append(i)

    df3 = df2[stalls]
    df3 = df3.reset_index()
    numpages = (df3.shape[0] + (ins_per_page - 1)) // ins_per_page # multiple charts if more than ins_per_page instructions are stalled
    for page in range(1, numpages + 1):
        first = ins_per_page * (page - 1)
        beyond = min([ins_per_page * page, df3.shape[0]])
        df4 = df3[first : beyond]
        if (df4.shape[0] > 1):	# draw line chart if there are at least 2 data points
            ax = df4.plot(y = stalls, kind = 'line', xlabel = "Offset", ylabel = "Events", fontsize = 6)
        else:	# draw bar chart otherwise
            ax = df4.plot(y = stalls, kind = 'bar', xlabel = "Offset", ylabel = "Events", fontsize = 6)
        ax.set_xticks(xticks[first : beyond], labels = xlabels[first : beyond], rotation = 90, fontsize = 4)
        plt.grid(visible = True, which = 'both', axis = 'y')
        plt.legend(loc = 'best', fontsize = 4)
        title = args.title + "\n(" + kernel + ")"
        if (numpages > 1):
            title += "(" + str(page) + "/" + str(numpages) + ")"
        plt.title(label = title, loc = 'center', fontsize = 8, wrap = True)
        plt.tight_layout()
        fig = ax.get_figure()
        if (p == None):
            p = pdf(args.output)
        fig.savefig(p, format = 'pdf')
        plt.close(fig)	# close figure to save memory

    return p

def AnalyzeStallMetrics(args, device_data_df, kernel, http = False, pid = None, kernel_id = None):
    """Analyze the stalls of one kernel: by pid and kernel_id when both are given, as a
    metrics link names it, else by name (kernel); of every kernel when none is given."""
    by_id = (pid is not None) and (kernel_id is not None)
    if ((http == True) and (kernel is None) and not by_id):
        return None, None

    buf = None
    stall_analysis_report_out = None
    if ((http == False) and (args.report is not None)):
        stall_analysis_report_out = open(args.report, "w")

    df = device_data_df
    stalls = StallColumns(df)
    if (len(stalls) == 0):
        msg = "No stall metrics in the input data. Was it collected with vtune-lite --stall-sampling?"
        if (http == False):
            print(msg)
        if (stall_analysis_report_out is not None):
            stall_analysis_report_out.close()
        return msg, None

    ranges = KernelRanges(df)
    selection = None    # the kernel asked for, as messages name it
    if (by_id):
        selection = "kernel id " + str(kernel_id) + " of pid " + str(pid)
        ranges = [r for r in ranges if ((r[1] == pid) and (r[2] == kernel_id))]
    elif (kernel is not None):
        kernels = [r for r in ranges if (r[0] == kernel)]
        if (len(kernels) == 0):
            # the name may still carry the kernel shape the trace shows
            pos = kernel.rfind('[')
            if (pos != -1):
                kernel = kernel[0:pos]
                kernels = [r for r in ranges if (r[0] == kernel)]
        selection = "kernel " + kernel
        ranges = kernels
    if ((selection is not None) and (len(ranges) == 0)):
        msg = "No metric data for " + selection
        if (http == False):
            print(msg)
        if (stall_analysis_report_out is not None):
            stall_analysis_report_out.close()
        return msg, None

    p = None
    tmpdir = None
    tmpfile = None
    if (http == True):
        tmpdir = tempfile.TemporaryDirectory()
        tmpfile = os.path.join(tmpdir.name, "stallchart.pdf")
        p = pdf(tmpfile)

    analyzed = 0
    for kname, pid, kernelid, start, stop in ranges:
        label = StallKernelLabel(kname, pid, kernelid)
        df2 = NonZeroStallRows(df.iloc[start : stop], stalls)   # data frame of the kernel of interest
        if (df2.shape[0] == 0):
            print("\nNo stall events for kernel " + label)
            continue

        p = PlotStallChart(args, label, df2, stalls, p)

        report = BuildStallReport(label, args, df2, stalls)
        if (stall_analysis_report_out is not None):
            print(report, file = stall_analysis_report_out)
        WriteOutStallReport(report, p)

        analyzed = analyzed + 1
        print("\nAnalyzed kernel " + label)

    if (p != None):
        p.close()

    if (http == True):
        if (analyzed > 0):
            buf = io.BytesIO()
            fp = open(tmpfile, "rb")
            buf.write(fp.read())
            fp.close()
            os.remove(tmpfile)
        tmpdir.cleanup()
    else:
        if (analyzed > 0):
            print("\nStall metric charts are stored in file " + args.output + " in PDF format")
        if (stall_analysis_report_out is not None):
            stall_analysis_report_out.close()
            if (analyzed > 0):
                print("Stall report is also stored in file " + args.report)

    if (analyzed == 0):
        msg = "No stall events in the input data"
        if (selection is not None):
            msg = "No stall events for " + selection + " in the input data"
        return msg, None

    return None, buf

def PlotKernelInstancePerfMetrics(args, kernel, df, metric_sets_cleansed, throughputs_sets_cleansed, p):
    k = 0
    counting = True
    start = -1
    stop = -1
    instancefound = False

    for index, row in df.iterrows():
        if (pd.isna(row['Kernel']) == False):
            if ((row['Kernel'] == kernel) and (counting == True)):
                k = k + 1			# found kernel of interest
                counting = False		# set to false so this block will not enter again for this instance
                if (k == args.instance):	# found instance of interest
                    start = index
                    instancefound = True
        else:
            counting = True			# a new kernel and/or a new instance starts in the data frame
            if (instancefound == True):
                stop = index
                break

    if ((instancefound == True) and (stop == -1)):	# the instance of interest is at the end of data frame
        stop = df.shape[0]

    if (instancefound == False):
        print("No metric data for instance " + str(args.instance) + " of kernel " + kernel)
        return False, p

    df2 = df[start : stop]	# data frame of the instance of interest
    analyzed = False
    for metrics_cleansed, label in zip(metric_sets_cleansed, args.ylabel):
        df3 = df2[metrics_cleansed]

        if (df3.shape[0] > 0):
            if (df3.shape[0] > 1):
                ax = df3.plot(y = metrics_cleansed, kind = 'line', xlabel = args.xlabel, ylabel = label)
            else:
                ax = df3.plot(y = metrics_cleansed, kind = 'bar', xlabel = args.xlabel, ylabel = label)
            plt.grid(visible = True, which = 'both', axis = 'y')
            plt.legend(loc = 'best', fontsize = 4)
            plt.title(label = args.title + "\n(" + kernel + ")", loc = 'center', fontsize = 8, wrap = True)
            plt.tight_layout()
            if (p == None):
                p = pdf(args.output)
            fig = ax.get_figure()
            fig.savefig(p, format = 'pdf')
            plt.close(fig)	# close figure to save memory
            analyzed = True
        else:
            break

    if (analyzed == True):
        for throughputs_cleansed in throughputs_sets_cleansed:
            df3 = df2[throughputs_cleansed]
            df3 = (df3.iloc[:, 1:]).div(df3.iloc[:, 0], axis = 0)

            if (df3.shape[0] > 0):
                if (df3.shape[0] > 1):
                    ax = df3.plot(y = throughputs_cleansed[1:], kind = 'line', xlabel = args.xlabel, ylabel = 'Throughput(GB/s)')
                else:
                    ax = df3.plot(y = throughputs_cleansed[1:], kind = 'bar', xlabel = args.xlabel, ylabel = 'Throughput(GB/s)')

                plt.grid(visible = True, which = 'both', axis = 'y')
                plt.legend(loc = 'best', fontsize = 4)
                plt.title(label = args.title + "\n(" + kernel + ")", loc = 'center', fontsize = 8, wrap = True)
                plt.tight_layout()
                if (p == None):
                    p = pdf(args.output)
                fig = ax.get_figure()
                fig.savefig(p, format = 'pdf')
                plt.close(fig)	# close figure to save memory

            else:
                break

    return analyzed, p

def AnalyzePerfMetrics(args, device_data_df):
    metric_sets_cleansed = []
    for metric_set in args.metrics:
        metrics = metric_set.split(sep = ',')
        metrics_cleansed = []
        for metric in metrics:
            me = metric.strip()			# strip off leading and trailing whitespaces
            if (me not in device_data_df.columns):
                print("No metric data for " + metric)
                return
            else:
                metrics_cleansed.append(me)
        metric_sets_cleansed.append(metrics_cleansed)

    throughputs_sets_cleansed = []
    if (args.throughput is not None):
        for throughput_set in args.throughput:
            throughputs = throughput_set.split(sep = ',')
            throughputs_cleansed = ['GpuTime[ns]']
            for throughput in throughputs:
                bw = throughput.strip()			# strip off leading and trailing whitespaces
                if (bw not in device_data_df.columns):
                    print("No throughput data for " + bw)
                    return
                else:
                    throughputs_cleansed.append(bw)
            throughputs_sets_cleansed.append(throughputs_cleansed)

    p = None
    if (args.kernel is None):
        if (args.instance < 1):
            # all kernels and all instances
            start = 0
            stop = -1
            kernel = ""
            for index, row in device_data_df.iterrows():
                if (pd.isna(row['Kernel']) == True):
                    stop = index	# current kernel instance ends

                    df2 = device_data_df[start : stop]	# data frame of the instance of interest
                    analyzed = False
                    for metrics_cleansed, label in zip(metric_sets_cleansed, args.ylabel):
                        df3 = df2[metrics_cleansed]
                        if (df3.shape[0] > 0):
                            if (df3.shape[0] > 1):
                                ax = df3.plot(y = metrics_cleansed, kind = 'line', xlabel = args.xlabel, ylabel = label)
                            else:
                                ax = df3.plot(y = metrics_cleansed, kind = 'bar', xlabel = args.xlabel, ylabel = label)

                            plt.grid(visible = True, which = 'both', axis = 'y')
                            plt.legend(loc = 'best', fontsize = 4)
                            plt.title(label = args.title + "\n(" + kernel + ")", loc = 'center', fontsize = 8, wrap = True)
                            plt.tight_layout()
                            if (p == None):
                                p = pdf(args.output)
                            fig = ax.get_figure()
                            fig.savefig(p, format = 'pdf')
                            plt.close(fig)	# close figure to save memory
                            analyzed = True
                        else:
                            break

                    if (analyzed == True):
                        for throughputs_cleansed in throughputs_sets_cleansed:
                            df3 = df2[throughputs_cleansed]
                            df3 = (df3.iloc[:, 1:]).div(df3.iloc[:, 0], axis = 0)

                            if (df3.shape[0] > 0):
                                if (df3.shape[0] > 1):
                                    ax = df3.plot(y = throughputs_cleansed[1:], kind = 'line', xlabel = args.xlabel, ylabel = 'Throughput(GB/s)')
                                else:
                                    ax = df3.plot(y = throughputs_cleansed[1:], kind = 'bar', xlabel = args.xlabel, ylabel = 'Throughput(GB/s)')

                                plt.grid(visible = True, which = 'both', axis = 'y')
                                plt.legend(loc = 'best', fontsize = 4)
                                plt.title(label = args.title + "\n(" + kernel + ")", loc = 'center', fontsize = 8, wrap = True)
                                plt.tight_layout()
                                if (p == None):
                                    p = pdf(args.output)
                                fig = ax.get_figure()
                                fig.savefig(p, format = 'pdf')
                                plt.close(fig)	# close figure to save memory
                                analyzed = True
                            else:
                                break

                        print("Analyzed kernel " + kernel)
                    else:
                        print("No samples for kernel " + kernel)

                    kernel = ""	# reset kernel name to empty
                else:
                    if (kernel == ""):
                        start = index	# a new kernel instance starts
                        kernel = row['Kernel']

        else:
            # specified instance of all kernels
            kernels = device_data_df['Kernel'].unique()
            for kernel in kernels:
                if (pd.isna(kernel) == True):
                    continue

                analyzed, p = PlotKernelInstancePerfMetrics(args, kernel, device_data_df, metric_sets_cleansed, throughputs_sets_cleansed, p)
                if (analyzed == True):
                    print("Analyzed kernel " + kernel)

    else:
        if (args.instance < 1):
            # specified kernel all instances
            counting = True
            start = -1
            stop = -1
            instance = 0
            for index, row in device_data_df.iterrows():
                if (pd.isna(row['Kernel']) == False):
                    if ((row['Kernel'] == args.kernel) and (counting == True)):
                        start = index			# found kernel of interest
                        counting = False		# set to false so this block will not enter again for this instance
                else:
                    if (counting == False):
                        # instance ends
                        stop = index
                        df2 = device_data_df[start : stop]	# data frame of the instance of interest
                        analyzed = False
                        for metrics_cleansed, label in zip(metric_sets_cleansed, args.ylabel):
                            df3 = df2[metrics_cleansed]

                            instance = instance + 1
                            if (df3.shape[0] > 0):
                                if (df3.shape[0] > 1):
                                    ax = df3.plot(y = metrics_cleansed, kind = 'line', xlabel = args.xlabel, ylabel = label)
                                else:
                                    ax = df3.plot(y = metrics_cleansed, kind = 'bar', xlabel = args.xlabel, ylabel = label)

                                plt.grid(visible = True, which = 'both', axis = 'y')
                                plt.legend(loc = 'best', fontsize = 4)
                                plt.title(label = args.title + "\n(" + args.kernel + ")", loc = 'center', fontsize = 8, wrap = True)
                                plt.tight_layout()
                                if (p == None):
                                    p = pdf(args.output)
                                fig = ax.get_figure()
                                fig.savefig(p, format = 'pdf')
                                plt.close(fig)	# close figure to save memory
                                analyzed = True
                            else:
                                break

                        if (analyzed):
                            for throughputs_cleansed in throughputs_sets_cleansed:
                                df3 = df2[throughputs_cleansed]
                                df3 = (df3.iloc[:, 1:]).div(df3.iloc[:, 0], axis = 0)

                                if (df3.shape[0] > 0):
                                    if (df3.shape[0] > 1):
                                        ax = df3.plot(y = throughputs_cleansed[1:], kind = 'line', xlabel = args.xlabel, ylabel = 'Throughput(GB/s)')
                                    else:
                                        ax = df3.plot(y = throughputs_cleansed[1:], kind = 'bar', xlabel = args.xlabel, ylabel = 'Throughput(GB/s)')

                                    plt.grid(visible = True, which = 'both', axis = 'y')
                                    plt.legend(loc = 'best', fontsize = 4)
                                    plt.title(label = args.title + "\n(" + args.kernel + ")", loc = 'center', fontsize = 8, wrap = True)
                                    plt.tight_layout()
                                    if (p == None):
                                        p = pdf(args.output)
                                    fig = ax.get_figure()
                                    fig.savefig(p, format = 'pdf')
                                    plt.close(fig)	# close figure to save memory
                                    analyzed = True
                                else:
                                    break

                            print("Analyzed instance " + str(instance) + " of kernel " + args.kernel)
                        else:
                            print("No samples for instance " + str(instance) + " of kernel " + args.kernel)

                        # continue scan for next instance
                        counting = True			# a new kernel and/or a new instance starts in the data frame
                        start = -1
                        stop = -1

            if ((start != -1) and (stop == -1)):	# the instance of interest is at the end of data frame
                stop = device_data_df.shape[0]

                df2 = device_data_df[start : stop]	# data frame of the instance of interest
                analyzed = False
                for metrics_cleansed, label in zip(metric_sets_cleansed, args.ylabel):
                    df3 = df2[metrics_cleansed]

                    instance = instance + 1
                    if (df3.shape[0] > 0):
                        if (df3.shape[0] > 1):
                            ax = df3.plot(y = metrics_cleansed, kind = 'line', xlabel = args.xlabel, ylabel = label)
                        else:
                            ax = df3.plot(y = metrics_cleansed, kind = 'bar', xlabel = args.xlabel, ylabel = label)

                        plt.grid(visible = True, which = 'both', axis = 'y')
                        plt.legend(loc = 'best', fontsize = 4)
                        plt.title(label = args.title + "\n(" + args.kernel + ")", loc = 'center', fontsize = 8, wrap = True)
                        plt.tight_layout()
                        if (p == None):
                            p = pdf(args.output)
                        fig = ax.get_figure()
                        fig.savefig(p, format = 'pdf')
                        plt.close(fig)	# close figure to save memory
                        analyzed = True
                    else:
                        break

                if (analyzed == True):
                    for throughputs_cleansed in throughputs_sets_cleansed:
                        df3 = df2[throughputs_cleansed]
                        df3 = (df3.iloc[:, 1:]).div(df3.iloc[:, 0], axis = 0)

                        if (df3.shape[0] > 0):
                            if (df3.shape[0] > 1):
                                ax = df3.plot(y = throughputs_cleansed[1:], kind = 'line', xlabel = args.xlabel, ylabel = 'Throughput(GB/s)')
                            else:
                                ax = df3.plot(y = throughputs_cleansed[1:], kind = 'bar', xlabel = args.xlabel, ylabel = 'Throughput(GB/s)')

                            plt.grid(visible = True, which = 'both', axis = 'y')
                            plt.legend(loc = 'best', fontsize = 4)
                            plt.title(label = args.title + "\n(" + kernel + ")", loc = 'center', fontsize = 8, wrap = True)
                            plt.tight_layout()
                            if (p == None):
                                p = pdf(args.output)
                            fig = ax.get_figure()
                            fig.savefig(p, format = 'pdf')
                            plt.close(fig)	# close figure to save memory
                            analyzed = True
                        else:
                            break

                    print("Analyzed instance " + str(instance) + " of kernel " + args.kernel)
                else:
                    print("No samples for " + str(instance) + " of kernel " + args.kernel)

        else:
            # specified kernel specified instance
            analyzed, p = PlotKernelInstancePerfMetrics(args, args.kernel, device_data_df, metric_sets_cleansed, throughputs_sets_cleansed, p)
            if (analyzed == True):
                print("Performance metric chart for instance " + str(args.instance) + " of kernel " + args.kernel + " hsa been successfully generated")
            else:
                print("No performance data for instance " + str(args.instance) + " of kernel " + args.kernel)

    if (p != None):
        p.close()
        print("Performance metric charts are successfully generated in PDF format")
    else:
        print("No performance metric data for kernel or kernel instance")

def HttpAnalyzePerfMetrics(args, device_data_df, instance):
    if (args.metrics is None):
        return None, None

    device_data_df = device_data_df.loc[device_data_df['GlobalInstanceId'] == float(instance)]
    if (device_data_df.shape[0] == 0):
        return None, None

    buf = None
    metric_sets_cleansed = []
    for metric_set in args.metrics:
        metrics = metric_set.split(sep = ',')
        metrics_cleansed = []
        for metric in metrics:
            me = metric.strip()			# strip off leading and trailing whitespaces
            if (me not in device_data_df.columns):
                msg = "No metric data for " + metric + ". Is the metric name correctly spelled?"
                return msg, None
            else:
                metrics_cleansed.append(me)
        metric_sets_cleansed.append(metrics_cleansed)

    throughputs_sets_cleansed = []
    if (args.throughput is not None):
        for throughput_set in args.throughput:
            throughputs = throughput_set.split(sep = ',')
            throughputs_cleansed = ['GpuTime[ns]']
            for throughput in throughputs:
                bw = throughput.strip()			# strip off leading and trailing whitespaces
                if (bw not in device_data_df.columns):
                    msg = "No metric data for " + bw + ". Is the metric name correctly spelled?"
                    return msg, None
                else:
                    throughputs_cleansed.append(bw)
            throughputs_sets_cleansed.append(throughputs_cleansed)

    p = None
    for metrics_cleansed, label in zip(metric_sets_cleansed, args.ylabel):
        df2 = device_data_df[metrics_cleansed]

        if (df2.shape[0] > 0):
            if (df2.shape[0] > 1):
                ax = df2.plot(y = metrics_cleansed, kind = 'line', xlabel = args.xlabel, ylabel = label)
            else:
                ax = df2.plot(y = metrics_cleansed, kind = 'bar', xlabel = args.xlabel, ylabel = label)
            plt.grid(visible = True, which = 'both', axis = 'y')
            plt.legend(loc = 'best', fontsize = 4)
            kernel = device_data_df.iloc[0]['Kernel']
            plt.title(label = args.title + "\n(" + kernel + ")", loc = 'center', fontsize = 8, wrap = True)
            plt.tight_layout()

            fig = ax.get_figure()
            if (p == None):
                tmpdir = tempfile.TemporaryDirectory()
                tmpfile = os.path.join(tmpdir.name, "perfchart.pdf")
                p = pdf(tmpfile)
            fig.savefig(p, format = 'pdf')
            plt.close(fig)  # close figure to save memory
        else:
            break

    if (p != None):
        for throughputs_cleansed in throughputs_sets_cleansed:
            df2 = device_data_df[throughputs_cleansed]
            df2 = (df2.iloc[:, 1:]).div(df2.iloc[:, 0], axis = 0)
            if (df2.shape[0] > 0):
                if (df2.shape[0] > 1):
                    ax = df2.plot(y = throughputs_cleansed[1:], kind = 'line', xlabel = args.xlabel, ylabel = 'Throughput(GB/s)')
                else:
                    ax = df2.plot(y = throughputs_cleansed[1:], kind = 'bar', xlabel = args.xlabel, ylabel = 'Throughput(GB/s)')

                plt.grid(visible = True, which = 'both', axis = 'y')
                plt.legend(loc = 'best', fontsize = 4)
                plt.title(label = args.title + "\n(" + kernel + ")", loc = 'center', fontsize = 8, wrap = True)
                plt.tight_layout()
                fig = ax.get_figure()
                fig.savefig(p, format = 'pdf')
                plt.close(fig)	# close figure to save memory
            else:
                break

        p.close()
        buf = io.BytesIO()
        fp = open(tmpfile, "rb")
        buf.write(fp.read())
        fp.close()
        os.remove(tmpfile)
        tmpdir.cleanup()

    return None, buf


def _utc_now():
    return datetime.now(timezone.utc)


def GenerateSelfSignedCertificate(cert, key, *, reuse_key=False):
    require_certificate_dependency()
    from ipaddress import ip_address
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    private = (serialization.load_pem_private_key(Path(key).read_bytes(), password=None) if reuse_key
               else rsa.generate_private_key(public_exponent=65537, key_size=2048))
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = _utc_now()
    leaf = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(private.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ip_address("127.0.0.1"))]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                                         key_encipherment=True, data_encipherment=False, key_agreement=False,
                                         key_cert_sign=False, crl_sign=False, encipher_only=False,
                                         decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(private, hashes.SHA256()))
    if not reuse_key:
        Path(key).write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                    serialization.NoEncryption()))
    Path(cert).write_bytes(leaf.public_bytes(serialization.Encoding.PEM))


def _register_generated_certificate(cert):
    """Trust only the freshly generated server leaf, never a supplied certificate."""
    if sys.platform in ("win32", "darwin"):
        try:
            if sys.platform == "win32":
                # Chrome does not consult CurrentUser\TrustedPeople for TLS server trust.
                tool = Path(os.environ["SystemRoot"]) / "System32" / "certutil.exe"
                cmd = [tool, "-user", "-addstore", "Root", cert]
                store = r"CurrentUser\Root"
            else:
                tool = "/usr/bin/security"
                store = subprocess.check_output([tool, "login-keychain", "-d", "user"], text=True).strip().strip('"')
                if not store:
                    raise OSError("No login keychain configured")
                cmd = [tool, "add-trusted-cert", "-r", "trustRoot", "-p", "ssl", "-s", "localhost",
                       "-k", store, cert]
            print(f"Registering the public localhost certificate in {store}; your OS may ask for approval.",
                  file=sys.stderr, flush=True)
            subprocess.run(cmd, check=True)
        except (OSError, KeyError, subprocess.CalledProcessError) as error:
            print(f"Certificate registration failed: {error}.", file=sys.stderr)
            return False
        return True
    if not sys.platform.startswith("linux"):
        print(f"To avoid browser warnings, trust the public certificate {cert}.", file=sys.stderr)
        return False
    tool = shutil.which("certutil")
    from vtune_lite_tools.browser_trust import chromium_db, native_chromium_trust, nss_install_hint, print_trust_warning
    home = Path.home()
    database = chromium_db()
    der = ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))
    nickname = "VTune Lite localhost " + hashlib.sha256(der).hexdigest()[:12]
    try:
        from vtune_lite_tools.metrics_access import _check_posix_parent
        if database.resolve() != home.resolve() / database.relative_to(home):
            raise PermissionError("NSS database path contains a symbolic link")
        directory = home.resolve()
        _check_posix_parent(directory)
        for part in database.relative_to(home).parts:
            directory = directory / part
            directory.mkdir(mode=0o700, exist_ok=True)
            _check_posix_parent(directory)
        if database.stat().st_uid != os.geteuid() or any(p.is_symlink() for p in database.iterdir()):
            raise PermissionError("Expected an NSS database belonging to the current user without symbolic links")
        db = ["-d", f"sql:{database}"]
        if tool:
            if not (database / "cert9.db").exists():
                subprocess.run([tool, "-N", *db, "--empty-password"], check=True, stdin=subprocess.DEVNULL)
            subprocess.run([tool, "-A", *db, "-n", nickname, "-t", "P,,", "-i", cert],
                           check=True, stdin=subprocess.DEVNULL)
        else:
            native_chromium_trust(database, der, nickname)
    except (OSError, subprocess.SubprocessError) as error:
        hint = f"\nTo install NSS certutil:\n{nss_install_hint()}" if not tool else ""
        print_trust_warning(f"Could not register the certificate in {database}: {error}.{hint}")
        return False
    else:
        print(f"Trusted {nickname} in your NSS database ({database}).", file=sys.stderr)
        return True


def _certificate_marker(parent, pem, kind):
    return parent / (kind + "-" + hashlib.sha256(pem).hexdigest())


def _try_pending_registration(cert, pending):
    # Consume authorization before touching the store. A crash after a successful
    # import must not cause a later launch to undo a user's revocation.
    pending.unlink()
    if not _register_generated_certificate(cert):
        pending.touch(mode=0o600)
        print(f"Trust registration for {cert} is pending; will retry at next HTTPS startup.", file=sys.stderr)


def _manage_localhost_certificate(cert, key, enroll):
    require_certificate_dependency()
    from cryptography import x509
    from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
    from cryptography.x509.oid import ExtendedKeyUsageOID
    from vtune_lite_tools.browser_trust import certificate_validity
    from vtune_lite_tools.metrics_access import private_directory

    pem = cert.read_bytes()
    marker = _certificate_marker(cert.parent, pem, "renew")
    pending = _certificate_marker(cert.parent, pem, "pending-trust")
    if not enroll and not marker.is_file():
        return
    leaf = x509.load_pem_x509_certificate(pem)
    if enroll:
        from ipaddress import ip_address
        try:
            san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            if (leaf.subject != leaf.issuer or leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
                    or set(san) != {x509.DNSName("localhost"), x509.IPAddress(ip_address("127.0.0.1"))}
                    or list(leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value) !=
                    [ExtendedKeyUsageOID.SERVER_AUTH]):
                raise ValueError("Unexpected certificate subject, names, or usage")
            leaf.verify_directly_issued_by(leaf)
        except (x509.ExtensionNotFound, x509.DuplicateExtension, x509.UnsupportedGeneralNameType,
                InvalidSignature, UnsupportedAlgorithm, TypeError, ValueError) as error:
            raise ValueError(f"Only a self-signed localhost server certificate can be enrolled: {error}") from error
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
        marker.touch(mode=0o600, exist_ok=True)
    now = _utc_now()
    validity = certificate_validity(leaf)
    if validity is None:
        print(f"Not checking the expiry of {cert}: renewal needs cryptography >= 41.", file=sys.stderr)
    if validity is None or validity[1] > now + timedelta(days=30):
        if pending.is_file():
            _try_pending_registration(cert, pending)
        return
    with private_directory(for_tls=True) as directory:
        replacement = directory / "localhost.crt"
        GenerateSelfSignedCertificate(replacement, key, reuse_key=True)
        if os.name == "posix":
            replacement.chmod(0o600)
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(replacement, key)
        expired = validity[1] <= now
        if not expired and not _register_generated_certificate(replacement):
            print(f"Renewal deferred: keeping {cert}; will retry at next HTTPS startup.", file=sys.stderr)
            return
        if cert.read_bytes() != pem:
            return  # Another launch already renewed this certificate.
        new_pem = replacement.read_bytes()
        _certificate_marker(cert.parent, new_pem, "renew").touch(mode=0o600)
        new_pending = _certificate_marker(cert.parent, new_pem, "pending-trust")
        if expired:
            new_pending.touch(mode=0o600)
        os.replace(replacement, cert)
        marker.unlink(missing_ok=True)
        pending.unlink(missing_ok=True)
        print(f"Renewed {cert}.", file=sys.stderr)
        if expired:
            _try_pending_registration(cert, new_pending)


@contextmanager
def _identity_lock(parent):
    # Do not mistake a second launch partway through publication for a missing file.
    # OS locks are released even if the viewer crashes.
    path = parent / ".localhost.lock"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    except FileExistsError:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
        created = False
    else:
        created = True
    with os.fdopen(fd, "r+b") as lock:
        if created and os.name == "posix":
            os.fchmod(fd, 0o600)
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _move_tls_file_exclusive(source, destination):
    try:
        os.link(source, destination)
    except FileExistsError:
        raise
    except (OSError, NotImplementedError):
        pass
    else:
        source.unlink()
        return
    # Without hard links, reserve the name under the identity lock before
    # moving the complete file into place on the same filesystem.
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        os.replace(source, destination)
    except OSError:
        destination.unlink()
        raise


def _prepare_default_pair(parent, cert, key, enroll):
    from vtune_lite_tools.metrics_access import private_directory
    existing = [path for path in (cert, key) if os.path.lexists(path)]
    for path in existing:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Expected a regular file for HTTPS metrics: {path}")
        if path == key and os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise PermissionError(f"HTTPS metrics key {key} must belong to you and be owner-only (chmod 600).")
    if len(existing) == 2:
        _manage_localhost_certificate(cert, key, enroll)
        return
    with private_directory(for_tls=True) as directory:
        new_cert, new_key = directory / cert.name, directory / key.name
        with os.fdopen(os.open(new_key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
            if os.name == "posix":
                os.fchmod(stream.fileno(), 0o600)
        GenerateSelfSignedCertificate(new_cert, new_key)
        if os.name == "posix":
            new_cert.chmod(0o600)
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(new_cert, new_key)
        if existing:
            survivor, = existing
            backup = parent / f"{survivor.name}.{directory.name}.bak"
            _move_tls_file_exclusive(survivor, backup)
            print(f"Saved incomplete TLS identity file as {backup}.", file=sys.stderr)
        pem = new_cert.read_bytes()
        pending = _certificate_marker(parent, pem, "pending-trust")
        _certificate_marker(parent, pem, "renew").touch(mode=0o600)
        pending.touch(mode=0o600)
        _move_tls_file_exclusive(new_key, key)
        try:
            _move_tls_file_exclusive(new_cert, cert)
        except OSError:
            key.unlink()
            raise
        print(f"Created {cert}.", file=sys.stderr)
        _try_pending_registration(cert, pending)


@contextmanager
def metrics_certificate(cert=None, key=None, *, enroll=False):
    if cert is None and key is None:
        from vtune_lite_tools.metrics_access import tls_directory
        parent = tls_directory()
        configured_cert, configured_key = parent / "localhost.crt", parent / "localhost.key"
        with _identity_lock(parent):
            _prepare_default_pair(parent, configured_cert, configured_key, enroll)
        yield str(configured_cert), str(configured_key)
    elif cert and key:
        yield cert, key
    else:
        raise ValueError("HTTPS requires both a certificate and a private key")


def IsId(text):
    """Tell whether text is an id of a metrics link: a non-empty run of ASCII digits that int() converts.

    text: a str, a path component of a metrics server request.
    str.isdigit() alone also accepts characters such as superscripts that int() rejects;
    isascii() excludes them, and "" is rejected because "".isdigit() is False. int()
    refuses a digit string past Python's length limit. Used by ParseMetricsRequest.
    """
    if (not (text.isascii() and text.isdigit())):
        return False
    try:
        int(text)
    except ValueError:
        return False
    return True

@dataclass(frozen = True)
class MetricsRequest:
    """The kernel instance a metrics link names, as strings; see ParseMetricsRequest.

    legacy links name the kernel by name: kernel is set,
    host, pid and kernel_id are None, and device may be None too.
    """
    instance: str
    device: Optional[str] = None
    host: Optional[str] = None
    pid: Optional[str] = None
    kernel_id: Optional[str] = None
    kernel: Optional[str] = None

def ParseMetricsRequest(path):
    """Parse a request path to the metrics server.

    path: the URL path of a kernel's metrics link, percent-escapes decoded first. Two
    shapes, both written by vtune-lite (MetricsLink in src/chromelogger.h):
        /<host>/<device>/<pid>/<kernel id>/<global instance id>    new link format
        /<kernel name>/<instance>[/<device>]                       old link format
    The ids must be ASCII decimal digits that int() converts (see IsId); the host and
    the kernel name are taken as is, the name without its surrounding double quotes.
    Returns (status, request): status is "ignore" for /favicon.ico, "invalid" for a path
    of neither shape, else "ok" with a MetricsRequest (None otherwise). Called by do_GET.
    """
    parts = unquote(path).split("/")
    if (len(parts) < 2):
        return "invalid", None
    if (parts[1] == "favicon.ico"): # ignore
        return "ignore", None
    if (parts[1] == ""):
        return "invalid", None

    if ((len(parts) == 6) and all(IsId(v) for v in parts[2:6])):
        return "ok", MetricsRequest(host = parts[1], device = parts[2], pid = parts[3],
                                    kernel_id = parts[4], instance = parts[5])

    # an old link format: the kernel by name, the device optional
    if ((len(parts) in (3, 4)) and all(IsId(v) for v in parts[2:])):
        return "ok", MetricsRequest(kernel = parts[1].strip('"'), instance = parts[2],
                                    device = parts[3] if (len(parts) == 4) else None)

    return "invalid", None

def metrics_server_tls_context(cert, key):
    if not ssl.HAS_TLSv1_3:
        raise OSError("HTTPS metrics require a Python SSL runtime with TLS 1.3 support")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(cert, key)
    if sys.platform.startswith("linux"):
        from vtune_lite_tools.browser_trust import report_browser_trust
        report_browser_trust(cert)
    return context


class _MetricsPDFServer(HTTPServer):
    def get_request(self):
        connection, address = super().get_request()
        try:
            # accept() must return before TLS negotiation so a silent peer cannot
            # hold the single-threaded matplotlib server indefinitely.
            connection.settimeout(5)
            return self.tls_context.wrap_socket(connection, server_side=True), address
        except BaseException:
            connection.close()
            raise


def PerfMetricsHTTPServer(args, metrics_info, *, trace_route=None):
    from vtune_lite_tools import metrics_session
    session = metrics_session.Session(8000)
    try:
        class PerfMetricsRequestHandler(BaseHTTPRequestHandler):
            # A browser can preconnect without sending headers. Do not let an
            # idle loopback socket monopolize the single-threaded PDF renderer.
            timeout = 5

            def log_request(self, code="-", size="-"):
                # Do not log request paths containing profiling metadata.
                pass

            def end_headers(self):
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                super().end_headers()

            def _send_invalid(self):
                self.send_header('Content-type', 'text/plain')
                self.end_headers()
                self.wfile.write(b'Invalid')

            def do_POST(self):
                cookie = session.redeem(self.headers.get("X-VTune-Start", ""), self.headers.get("Origin")) \
                    if self.path == "/_session" else None
                self.send_response(200 if cookie else 403)
                if cookie:
                    self.send_header("Set-Cookie", cookie)
                self.end_headers()
                if cookie:
                    self.wfile.write(session.prefix.encode())

            def do_GET(self):
                if (self.client_address[0] != "127.0.0.1"):
                    return
                path = self.path
                if not session.allowed(path, self.headers.get("Cookie", "")):
                    self.send_response(200 if path == "/_session" else 403)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(metrics_session.PAGE.encode())
                    return
                path = path[len(session.prefix):]
                status, request = ParseMetricsRequest(path)
                if (status == "ignore"):
                    self.send_response(204)
                    self.end_headers()
                    return

                self.send_response(200)
                if (status == "invalid"):
                    self._send_invalid()
                    return

                msg = None
                buf = None

                # The link names the device; one from before the ids may not. Search every
                # device when it names none, or one the data does not have (a single file
                # without a device banner, or an unknown device).
                device_info = None
                if (request.device is not None):
                    device_info = metrics_info.get_device(int(request.device))
                if device_info:
                    target_devices = [device_info]
                else:
                    target_devices = list(metrics_info.devices.values())

                for device_info in target_devices:
                    device_data_df = device_info.get_device_data()
                    if (device_data_df is None) or (device_data_df.shape[0] == 0):
                        msg = f"No metric data for device {device_info.device_id}"
                        continue
                    if metrics_info.is_eustall:
                        if (request.kernel is not None):
                            # a link from before the ids: the kernel by name, as it was
                            msg, buf = AnalyzeStallMetrics(args, device_data_df, request.kernel, http = True)
                        else:
                            msg, buf = AnalyzeStallMetrics(args, device_data_df, None, http = True,
                                                           pid = int(request.pid), kernel_id = int(request.kernel_id))
                    else:
                        msg, buf = HttpAnalyzePerfMetrics(args, device_data_df, request.instance)

                    if (buf is not None):
                        buf.seek(0)
                        try:
                            self.send_header('Content-type', 'application/pdf')
                            self.end_headers()
                            self.connection.settimeout(None)
                            self.wfile.write(buf.read())
                        except BrokenPipeError:
                            print("Try again please")
                            return
                        return
                    else:
                        if (msg is not None):
                            break

                self.send_header('Content-type', 'text/plain')
                self.end_headers()
                if (msg is not None):
                    self.wfile.write(bytes(msg, 'utf-8'))
                else:
                    self.wfile.write(b'No metric data collected or no metrics specified')

        # matplotlib does not like ThreadingHTTPServer
        redirect = args.http
        with _MetricsPDFServer(('127.0.0.1', 0 if redirect else 8000), PerfMetricsRequestHandler) as httpd:
            with metrics_certificate(args.certificate, args.key) as (cert, tls_key):
                httpd.tls_context = metrics_server_tls_context(cert, tls_key)
            from vtune_lite_tools.metrics_redirect import metrics_redirect
            with metrics_redirect(httpd.server_port, 8000) if redirect else nullcontext():
                with session.launch(trace_route):
                    httpd.serve_forever()

    except KeyboardInterrupt:
        print("Goodbye!")
        return

def main(args, *, trace_route=None):
    try:
        metrics_info = MetricsInfo(input_path=args.input,
                                   is_result_directory=args.result_dir)
    except Exception as e:
        print(f"Error: {e}")
        return 1 if trace_route else None

    if (args.list == True):
        metrics_info.print_data(args.output)
        return

    metric_ylabel_match = True
    if (((args.metrics is not None) and (args.ylabel is None)) or ((args.metrics is None) and (args.ylabel is not None))):
        metric_ylabel_match = False
    else:
        if ((args.metrics is not None) and (args.ylabel is not None) and (len(args.metrics) != len(args.ylabel))):
            metric_ylabel_match = False

    if (metric_ylabel_match == False):
        print("Number of metric sets does not match number of Y labels")
        return 1 if trace_route else None

    if ((args.https == True) and (args.http == True)):
        print("Options -p and -q cannot be used at the same time")
        return

    if ((args.https == True) or (args.http == True)):
        print("No output to file")
        print("Options -o/--output, -r/--report, -k/--kernel, -i/--instance and -d/--device are ignored if they are present")
        return PerfMetricsHTTPServer(args, metrics_info, trace_route=trace_route)

    if (args.output is None):
        print("Error: -o/--output is missing")
        return

    device_info = metrics_info.get_device(args.device)
    if device_info is None:
        print(f"Error: Device {args.device} not found in metrics data")
        return

    device_data_df = device_info.get_device_data()
    if (device_data_df is None) or (device_data_df.shape[0] == 0):
        print(f"No metric data for device {device_info.device_id}")
        return

    # The selected device's format, not is_eustall, which is the lowest-numbered device's.
    if (device_info.kind != "stall"):
        if (args.metrics is None):
            print("-m option is missing")
            return
        if (args.ylabel is None):
            print("-y option is missing")
            return
        if (len(args.metrics) != len(args.ylabel)):
            print("Numbers of -m options and -y options do not match")
            return
        AnalyzePerfMetrics(args, device_data_df)
    else:
        AnalyzeStallMetrics(args, device_data_df, args.kernel)

def run(argv=None):
    """Command-line entry point (vtune-lite-perfmetrics)."""
    args = ParseArguments(sys.argv[1:] if argv is None else argv)
    try:
        if (args.http or args.https) and bool(args.certificate) != bool(args.key):
            raise ValueError("Supply both --certificate and --key for HTTPS metrics")
        require_dependencies()
        if (args.http or args.https) and not args.certificate:
            require_certificate_dependency()
        return main(args)
    except (OSError, ValueError, ImportError) as error:
        raise SystemExit(f"vtune-lite-perfmetrics: {error}") from error


if __name__ == "__main__":
    sys.exit(run())
