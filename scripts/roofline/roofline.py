import argparse
import datetime
import roofline_libs as tools  # Ensure this module is available in your environment
import os
import glob
import shlex
import shutil
import subprocess
import sys
import textwrap 


def parse_arguments():
    """Parse command-line arguments."""
    description = textwrap.dedent('''\
        GPU Kernel Roofline

        Usage:
          run vtune-lite and roofline model at the same time:
             --app <application> --device <device-config> --output <output-file> 
          
          or
          
          run vtune-lite to profile the application, then run roofline model:
             --compute <compute-profile> --memory <memory-profile> --device <device-config> --output <output-file>

        Note: 
             --device is always required.
              
             You must provide either --app (application to profile) or both --compute and --memory:  
                                 
                To create <compute-profile> file using vtune-lite :
                    vtune-lite --g ComputeBasic -q --chrome-kernel-logging -o <compute-profile> <app>
                To create <memory-profile> file using vtune-lite : 
                    vtune-lite --g VectorEngine138 -q --chrome-kernel-logging -o <memory-profile> <app>                            

            Use --vtune-lite to specify the path to vtune-lite executable if it is not set in PATH.

        Examples:
          1. To profile an application:

             python /path/to//roofline.py  --device /path/to/device_configs/PVC_1tile.csv --output demm  --app ./a.out

          2. To use pre-generated metrics files:

             python /path/to/roofline.py --device device_configs/PVC_1tile.csv --compute example/gemm_fp16_flops.metrics.1799853.csv  --memory  example/gemm_fp16_bytes.metrics.1799860.csv  --output toto
            
          3. To specify the path to the vtune-lite executable:
             python /path/to/roofline.py  --app ./my_application --device ./device_config.json --output result.html --vtune-lite /path/to/vtune-lite --output toto
    ''')

    parser = argparse.ArgumentParser(
        description=description,
        formatter_class=argparse.RawTextHelpFormatter
    )

    parser.add_argument('--compute', required=False,
                        help='compute profile (metrics file) created by vtune-lite; its kernelinfo file must be beside it')
    parser.add_argument('--memory', required=False,
                        help='memory profile (metrics file) created by vtune-lite; its kernelinfo file must be beside it')
    parser.add_argument('--app', required=False, help='application to profile')
    parser.add_argument('--device', required=True, help='device configuration file')
    parser.add_argument('--output', required=True, help='output file in HTML format')
    parser.add_argument('--vtune-lite', required=False, help='path to vtune-lite executable if it is not set in PATH')
    args = parser.parse_args()

    # Ensure that either --app is provided or both --compute and --memory are provided
    if not args.app and not (args.compute and args.memory):
        parser.error("You must provide either --app or both --compute and --memory")

    return args


def find_vtune_lite(vtune_lite_path=None):
    """Find the vtune-lite executable."""
    if vtune_lite_path:
        if os.path.isfile(vtune_lite_path) and os.access(vtune_lite_path, os.X_OK):
            return vtune_lite_path
        else:
            raise FileNotFoundError(f"The specified vtune-lite path '{vtune_lite_path}' is not valid or not executable.")
    else:
        vtune_lite_path = shutil.which('vtune-lite')
        if vtune_lite_path:
            return vtune_lite_path
        else:
            raise EnvironmentError("The vtune-lite executable is not found in the PATH and no path was provided.")


def create_output_directory():
    """Create a directory with the current date."""
    current_datetime = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    output_dir = os.path.join(os.getcwd(), f"VtuneLite_result_{current_datetime}")
    os.makedirs(output_dir, exist_ok=True)
    return output_dir


def run_vtune_lite_commands(app, output_dir, vtune_lite_path):
    """Run vtune-lite commands to generate metrics files."""
    # --app is either a bare application path (possibly containing spaces) or
    # an application plus its arguments in one string. Treat an existing file
    # as a single token; otherwise split it with shell-like rules instead of
    # handing the whole line to a shell (shell=False prevents metacharacter
    # injection).
    if os.path.isfile(app):
        app_command = [app]
    else:
        app_command = shlex.split(app)
    commands = [
        [
            vtune_lite_path,
            '--group', 'ComputeBasic',
            '--demangle', '-q',
            '--chrome-kernel-logging',
            '-o', os.path.join(output_dir, '_IntelGPUBasic'),
            *app_command
        ],
        [
            vtune_lite_path,
            '--group', 'VectorEngine138',
            '--demangle', '-q',
            '--chrome-kernel-logging',
            '-o', os.path.join(output_dir, '_IntelGPUCompute'),
            *app_command
        ]
    ]

    # Execute the commands
    for command in commands:
        print("The command is", command)
        subprocess.run(command, check=True)


def find_metrics_files(output_dir, pattern):
    """All metrics files matching the pattern, one per profiled process.

    They are read one by one rather than merged: each has its kernel info file beside it,
    and global instance ids are only unique within one file.
    """
    files = sorted(glob.glob(os.path.join(output_dir, pattern)))
    print(f"Found {len(files)} {pattern} file(s) in {output_dir}")
    return files


def process_results(compute, memory, device, output_name):
    """Process the results and generate the roofline plot. Returns the exit code."""
    current_platform = tools.Platform(device)
    try:
        result = tools.read_vtune_lite_report(compute, memory)
    except ValueError as error:
        print(f"Error: {error}")
        return 1
    tools.summary(result, current_platform)
    tools.plot_html_roofline(result, current_platform, output_name)
    return 0


def main():
    args = parse_arguments()

    if args.app:
        vtune_lite_path = find_vtune_lite(args.vtune_lite)
        output_dir = create_output_directory()
        try:
            run_vtune_lite_commands(args.app, output_dir, vtune_lite_path)
        except BaseException:
            # A failed or interrupted vtune-lite run must not leave partial
            # metric files behind: the directory name has one-second
            # granularity, so an immediate retry could reuse it and merge
            # stale partial results.
            shutil.rmtree(output_dir, ignore_errors=True)
            raise
        try:
            flops_paths = find_metrics_files(output_dir, '*_IntelGPUCompute.metrics*')
            bytes_paths = find_metrics_files(output_dir, '*_IntelGPUBasic.metrics*')
            if not flops_paths or not bytes_paths:
                print(f"Error: vtune-lite wrote no compute or no memory metrics files in {output_dir}")
                return 1
            return process_results(flops_paths, bytes_paths, args.device, args.output)
        finally:
            # Remove the output directory
            shutil.rmtree(output_dir, ignore_errors=True)
            print(f"Output directory {output_dir} has been removed.")

    return process_results(args.compute, args.memory, args.device, args.output)


if __name__ == "__main__":
    sys.exit(main())
