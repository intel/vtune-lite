#==============================================================
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: MIT
# =============================================================

import os
import sys
import argparse
import json
import tempfile
import math
import shutil
from pathlib import Path

def ParseCommandLineArgs():
    parser = argparse.ArgumentParser(description = 'Merge vtune-lite result files')
    parser.add_argument('inputFiles', nargs = '*', help = 'list of files to merge')
    parser.add_argument('--result-dir', help = 'path to result directory containing trace files')    
    parser.add_argument('--ranks', type=int, nargs = '+', help = 'list of MPI ranks to include in merge (e.g., --ranks 0 1 2)')
    parser.add_argument('-o', '--outputFile', help = 'output file (default: vtune-lite.all.pftrace or vtune-lite.all.json in the current directory, after the input format)')

    args = parser.parse_args()

    if args.result_dir and args.inputFiles:
        parser.error("Cannot use both input files and --result-dir")
    
    if not args.result_dir and not args.inputFiles:
        parser.error("Must provide either input files or --result-dir")

    if args.ranks and not args.result_dir:
        parser.error("--ranks can only be used with --result-dir")
    
    input_files = []
    if args.result_dir:
        result_dir = Path(args.result_dir)
        if not result_dir.exists():
            parser.error(f"Directory '{args.result_dir}' does not exist")

        if not result_dir.is_dir():
            parser.error(f"'{args.result_dir}' is not a directory")

        if args.ranks:
            input_files = []
            for rank in args.ranks:
                rank_pattern = f"**/rank_{rank}.*/**/chrome_trace.json"
                input_files.extend([str(json_file) for json_file in result_dir.glob(rank_pattern)])
            if (len(input_files) == 0):
                for rank in args.ranks:
                    rank_pattern = f"**/rank_{rank}.*/**/chrome_trace.pftrace"
                    input_files.extend([str(json_file) for json_file in result_dir.glob(rank_pattern)])
            if (len(input_files) == 0):
                print(f'Trace file is missing under {result_dir}')
                exit(1)
        else:
            input_files = [str(json_file) for json_file in result_dir.rglob('chrome_trace.json')]
            if not input_files:
                input_files = [str(json_file) for json_file in result_dir.rglob('chrome_trace.pftrace')]
                if not input_files:
                    print(f'Trace file is missing under {result_dir}')
                    exit(1)
    else:
        input_files = args.inputFiles
        if not input_files:
            print("No input files provided")
            exit(1)

    return input_files, args.outputFile

def MergePerfettoTraces(inputFiles, outputFile):
    # Perfetto protobuf traces are a sequence of TracePacket messages; the
    # concatenation of valid traces is itself a valid trace, and vtune-lite emits
    # all ranks on a shared clock domain (REALTIME/BOOTTIME), so they align.
    # Merging is therefore a plain byte concatenation -- no JSON repair needed.
    # The inputs are checked first, so a missing one leaves no empty output behind.
    missing = [f for f in inputFiles if not os.path.isfile(f)]
    if missing:
        print(f"Error merging trace files: no such file: {', '.join(missing)}")
        return False
    try:
        with open(outputFile, 'wb') as ofp:
            for f in inputFiles:
                if os.stat(f).st_size == 0:
                    continue
                with open(f, 'rb') as fp:
                    shutil.copyfileobj(fp, ofp)  # streamed copy, bounded memory
        return True

    except Exception as e:
        print(f"Error merging trace files: {e}")
        return False

def RejectJsonConstant(name):
    """parse_constant for json.load: NaN and Infinity are not JSON, and a merged
    file holding one would not load in the trace viewers."""
    raise ValueError(f"{name} is not valid JSON")

def ParseFiniteFloat(text):
    """parse_float for json.load: a number too large for a float (1e400) would be
    written back as Infinity, which is not JSON either."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} does not fit a float")
    return value

TS_BASE_EVENT = "trace_ts_base_ns"

def GetTsBaseNs(events):
    """The base (ns since the Unix epoch) a trace's "ts" values are relative to, from its
    trace_ts_base_ns metadata event, or None for traces written before it existed."""
    for e in events:
        if e.get("ph") == "M" and e.get("name") == TS_BASE_EVENT:
            base = e.get("args", {}).get("base_ns")
            if isinstance(base, int):
                return base
    return None

def RealignEvents(events, from_base_ns, to_base_ns):
    """Re-express every "ts" (us) relative to to_base_ns instead of from_base_ns, and
    update the base metadata. Whole-microsecond multiples of the base shift are exact;
    the result is rounded to the ns to drop float noise."""
    shift_us = (from_base_ns - to_base_ns) / 1000.0
    for e in events:
        if "ts" in e and isinstance(e["ts"], (int, float)):
            e["ts"] = round(e["ts"] + shift_us, 3)
        if e.get("ph") == "M" and e.get("name") == TS_BASE_EVENT:
            e["args"]["base_ns"] = to_base_ns

def WriteEvents(ofp, events):
    """Append events to the open output as comma-terminated lines; True if any were written."""
    for e in events:
        ofp.write(json.dumps(e))
        ofp.write(',\n')
    return len(events) > 0

def merge_trace_files(input_files, output_file):
    """
    Merge multiple vtune-lite JSON files into a single output file.
    
    Args:
        input_files (list): List of input file paths to merge
        output_file (str): Path to the output file
    
    Returns:
        bool: True if successful, False otherwise
    """
    try:
        with open(output_file, 'w') as ofp:
            ofp.write('{\n')
            ofp.write('"traceEvents": [\n')
            has_events = False
            target_base = None  # the first based file's base; files with another base are realigned to it
            pending_legacy = tempfile.TemporaryFile(mode='w+')  # JSON lines of metadata-less (absolute ts) events seen before any base is known; on disk to keep memory at one input

            for i in range(0, len(input_files)):
                fsize = os.stat(input_files[i]).st_size
                if (fsize != 0):
                    valid = True
                    with open(input_files[i], 'r') as fp:
                        try:
                            data = json.load(fp, parse_constant=RejectJsonConstant, parse_float=ParseFiniteFloat)
                        except Exception as ex:
                            valid = False
                    if (valid == False):
                        # closing tags are likely missing in most cases
                        # add closing tags
                        with open(input_files[i], 'a') as fp:
                            try:
                                fp.write("\n]\n}\n")
                            except Exception as ex:
                                # give up
                                print("Failed to add closing tags to trace file " + input_files[i])
                                continue

                        # read the file again
                        rollback = False
                        with open(input_files[i], 'r') as fp:
                            try:
                                data = json.load(fp, parse_constant=RejectJsonConstant, parse_float=ParseFiniteFloat)
                            except Exception as ex:
                                # give up, but need to roll back the changes made to the file
                                rollback = True
                        if (rollback == True):
                            with open(input_files[i], 'a') as fp:
                                try:
                                    fp.truncate(fsize)
                                except Exception as ex:
                                    print("Failed to rollback the changes to trace file " + input_files[i])
                            print("Skip invalid trace file " + input_files[i])
                            continue
                        else:
                            print("File " + input_files[i] + " is modified with proper closing tags added")

                    if 'traceEvents' in data:
                        events = data['traceEvents']
                        base = GetTsBaseNs(events)
                        if base is None:
                            # A legacy trace carries absolute ts, i.e. base 0. Next to a based trace
                            # it must be realigned too, or it lands an epoch away from it.
                            if target_base is None:
                                for e in events:
                                    pending_legacy.write(json.dumps(e) + '\n')
                                continue
                            RealignEvents(events, 0, target_base)
                        elif target_base is None:
                            target_base = base
                            pending_legacy.seek(0)
                            for line in pending_legacy:
                                held = [json.loads(line)]
                                RealignEvents(held, 0, target_base)
                                has_events |= WriteEvents(ofp, held)
                            pending_legacy.seek(0)
                            pending_legacy.truncate()
                        elif base != target_base:
                            RealignEvents(events, base, target_base)
                        has_events |= WriteEvents(ofp, events)

            # only legacy inputs (no base anywhere): merged as they are
            pending_legacy.seek(0)
            for line in pending_legacy:
                ofp.write(line.rstrip('\n') + ',\n')
                has_events = True
            pending_legacy.close()

            if has_events:
                pos = ofp.tell() - 2  # undo last ',\n'
                ofp.seek(pos, os.SEEK_SET)
            ofp.write('\n]\n')
            ofp.write('}\n')
            
        return True
        
    except Exception as e:
        print(f"Error merging trace files: {e}")
        return False

def main():
    """Command-line entry point: merge the given trace files into one."""
    inputFiles, outputFile = ParseCommandLineArgs()

    # Route by format: .pftrace inputs merge by byte concatenation;
    # legacy .json inputs by the JSON path below. The two formats cannot be
    # merged together, so reject a mixed set
    perfetto_inputs = [f for f in inputFiles if f.endswith(".pftrace")]
    if outputFile is None:
        outputFile = "vtune-lite.all.pftrace" if perfetto_inputs else "vtune-lite.all.json"
    if perfetto_inputs or outputFile.endswith(".pftrace"):
        if len(perfetto_inputs) != len(inputFiles):
            json_inputs = [f for f in inputFiles if f not in perfetto_inputs]
            print("[ERROR] cannot merge mixed trace formats; got .pftrace "
                  "inputs {} and non-perfetto inputs {}. Merge each format "
                  "separately.".format(perfetto_inputs, json_inputs))
            return 1
        if not MergePerfettoTraces(perfetto_inputs, outputFile):
            return 1
        print(f"Successfully merged {len(perfetto_inputs)} files into {outputFile}")
        return 0

    success = merge_trace_files(inputFiles, outputFile)
    if success:
        print(f"Successfully merged {len(inputFiles)} files into {outputFile}")
        return 0
    print("Failed to merge trace files")
    return 1


if __name__ == "__main__":
    sys.exit(main())
