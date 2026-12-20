import json
import sys
import tempfile
import unittest
from unittest.mock import mock_open, patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from vtune_lite_tools import perfdashboard as app


class DataTest(unittest.TestCase):
    def test_eustall_error_does_not_echo_input(self):
        with patch.object(app, "read_metrics", side_effect=ValueError("private query detail")), \
             patch.object(app, "eustall_status") as status, patch("builtins.print"):
            self.assertFalse(app.init_eustall_from_csv_path("metrics.csv"))
            self.assertIn("Could not load", status.text)
            self.assertNotIn("private query detail", status.text)

    def test_counter_columns_require_units(self):
        frame = app.pd.DataFrame({
            "ContextID": [1], "SourceID": [2], "ReportReason": [3],
            "Counter[]": [4], "Counter[ ]": [5], "Counter[%]extra": [6],
            " QueryBeginTime[ns] ": [100], "CoreFrequencyMHz[MHz]": [900],
            "Active[%]": [42], "Reads[events]": [12],
            "Bandwidth[GB/s]": [1.5], "Duration[ns] ": [100],
            "Label[%]": ["invalid"],
        })
        self.assertEqual(set(app.counter_cols_from_df(frame)), {
            "Active[%]", "Reads[events]", "Bandwidth[GB/s]", "Duration[ns] ",
        })

    def test_counters_come_from_csv_headers(self):
        frame = app.pd.DataFrame({"Kernel": ["first"], "GlobalInstanceId": [1], "XVE_ACTIVE[%]": [42.], "ContextID": [123]})
        app.df_input1 = frame
        app.df_kernel = frame
        app.df_kernel2 = None
        app.csv1_col_map = app.build_counter_column_map(frame)
        app.df_col_map_dict[id(frame)] = app.csv1_col_map
        app.index_kernels(frame)
        app.counter_multi_choice.options = app.counter_cols_from_df(frame)
        self.assertEqual(app.counter_multi_choice.options, ["XVE_ACTIVE[%]"])
        app.select_kernel_by_gid(1)
        app.counter_multi_choice.value = ["XVE_ACTIVE[%]"]
        app.plot_custom_counters_callback()
        self.assertEqual(len(app.metric_plot_layout.children), 1)
        self.assertEqual(app.metric_plot_layout.children[0].children[0].renderers[0].data_source.data["y"], [42.])

    def read(self, metrics, kernelinfo=None, name="metrics.csv"):
        """read_metrics() of a metrics file, with its kernel info file beside it if given."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / name
            path.write_text(metrics)
            if kernelinfo is not None:
                (Path(directory) / name.replace("metrics", "kernelinfo")).write_text(kernelinfo)
            return app.read_metrics(str(path))

    def test_stalls_select_trace_kernel_not_gid_order(self):
        frame = app.pd.DataFrame({"Kernel": ["first", "second"], "Offset": ["0x00000100", "0x00000200"]})
        trace = {"traceEvents": [{"name": "second[SIMD32 {1} {2}]",
                                 "args": {"id": "19", "metrics": "http://localhost:8000/host/0/7/3/19"}}]}
        with patch("builtins.open", mock_open(read_data=json.dumps(trace))):
            selected = app.select_eustall_kernel(frame, "19", trace_path="trace.json")
        self.assertEqual(selected["Kernel"].tolist(), ["second"])
        self.assertEqual(app.select_eustall_kernel(frame, kernel_name="first")["Kernel"].tolist(), ["first"])
        with self.assertRaises(ValueError):
            app.select_eustall_kernel(frame, "99")

    def test_stalls_select_kernel_by_pid_and_kernel_id(self):
        # one name compiled twice, as Triton autotune does: the ids tell them apart
        frame = app.pd.DataFrame({"Kernel": ["gemm", "gemm"], "Pid": [7, 7], "KernelId": [1, 2],
                                  "Offset": ["0x00000100", "0x00000200"]})
        selected = app.select_eustall_kernel(frame, "19", pid="7", kernel_id="2")
        self.assertEqual(selected["Offset"].tolist(), ["0x00000200"])
        with self.assertRaises(ValueError):
            app.select_eustall_kernel(frame, pid="7", kernel_id="9")

    def test_hex_offsets(self):
        for value, expected in (("100", "0x0100"), (" 1a0", "0x01a0"),
                                ("0x100", "0x0100"), ("0x000001a8", "0x01a8"), (256, "0x0100")):
            self.assertEqual(app.fmt_ip(value), expected)

    def test_stall_table(self):
        metrics = (
            'Pid,KernelId,Source,Offset,Instruction,Dependency,Active[Events],SbidStall[Events]\n'
            '7,1,"gemm.cl:12",0x00000080,"mov (1|M0) r1.0<1>:ud r0.0<0;1,0>:ud","NA",1,2\n'
            '7,2,"NA",0x000001a8,"unknown","NA",0,5\n'
        )
        kernelinfo = 'Pid,KernelId,Kernel\n7,1,"GEMM"\n7,2,"COPY"\n'
        frame = self.read(metrics, kernelinfo)
        self.assertEqual(frame["Kernel"].tolist(), ["GEMM", "COPY"])
        self.assertEqual(frame["Pid"].tolist(), [7, 7])
        self.assertEqual(frame["KernelId"].tolist(), [1, 2])
        self.assertEqual(frame["Instruction"].tolist(), ["mov (1|M0) r1.0<1>:ud r0.0<0;1,0>:ud", "unknown"])
        self.assertEqual(app.fmt_ip(frame.loc[1, "Offset"]), "0x01a8")
        self.assertEqual(frame["SbidStall[Events]"].tolist(), [2, 5])
        chart = app.build_eu_stall_chart(frame)
        self.assertEqual(len(chart.children), 2)

    def test_stall_table_with_spaces(self):
        metrics = (
            'Pid, KernelId, Source, Offset, Instruction, Dependency, Active[Events], SbidStall[Events]\n'
            '7, 1, "gemm.cl:12", 0x00000080, "mov (1|M0) r1.0<1>:ud r0.0<0;1,0>:ud", "NA", 1, 2\n'
        )
        kernelinfo = 'Pid, KernelId, Kernel\n7, 1, "GEMM"\n'
        frame = self.read(metrics, kernelinfo)
        self.assertEqual(frame["Kernel"].tolist(), ["GEMM"])
        self.assertEqual(frame["Pid"].tolist(), [7])
        self.assertEqual(frame["KernelId"].tolist(), [1])
        self.assertEqual(frame["Instruction"].tolist(), ["mov (1|M0) r1.0<1>:ud r0.0<0;1,0>:ud"])
        self.assertEqual(frame["SbidStall[Events]"].tolist(), [2])

    def test_stall_table_with_repeated_columns_is_skipped(self):
        metrics = ('Pid,KernelId,Source,Offset,Instruction,Dependency,Active[Events],Active[Events]\n'
                   '7,1,"NA",0x00000080,"unknown","NA",1,2\n')
        with self.assertRaises(ValueError):    # no frame with data: "No metric data rows"
            self.read(metrics, 'Pid,KernelId,Kernel\n7,1,"GEMM"\n')

    def test_stall_table_without_instruction_is_skipped(self):
        metrics = 'Pid,KernelId,Source,Offset,Dependency,Active[Events]\n7,1,"NA",0x00000080,"NA",1\n'
        with self.assertRaises(ValueError):
            self.read(metrics, 'Pid,KernelId,Kernel\n7,1,"GEMM"\n')

    def test_timed_table_with_repeated_columns_is_skipped(self):
        metrics = "GlobalInstanceId, KernelInfoId, GpuTime[ns], GpuTime[ns]\n1, 0, 10, 11\n"
        with self.assertRaises(ValueError):
            self.read(metrics, 'KernelInfoId, Kernel\n0, "GEMM"\n')

    def test_query_of_two_devices(self):
        metrics = (
            "\n=== Device #0 Metrics ===\n"
            "GlobalInstanceId, KernelInfoId, SubDeviceId, GpuTime[ns], CounterA[%]\n"
            "1, 0, 0, 10, 1.5\n1, 0, 1, 11, 2.5\n"
            "\n=== Device #1 Metrics ===\n"
            "GlobalInstanceId, KernelInfoId, SubDeviceId, GpuTime[ns], CounterB[%]\n"
            "2, 1, 0, 20, 99\n"
        )
        kernelinfo = (
            "\n=== Device #0 Metrics ===\n"
            'KernelInfoId, Kernel\n0, "kernel,one"\n'
            "\n=== Device #1 Metrics ===\n"
            'KernelInfoId, Kernel\n1, "second"\n'
        )
        frame = self.read(metrics, kernelinfo)
        self.assertEqual(frame["Kernel"].tolist(), ["kernel,one", "kernel,one", "second"])
        self.assertEqual(frame["GlobalInstanceId"].tolist(), [1, 1, 2])
        self.assertEqual(frame["SubDeviceId"].tolist(), [0, 1, 0])
        self.assertEqual(frame["CounterA[%]"].tolist()[:2], [1.5, 2.5])
        self.assertEqual(frame.loc[2, "CounterB[%]"], 99)
        self.assertTrue(app.pd.isna(frame.loc[2, "CounterA[%]"]))

    def test_time_table_drops_instance_separators(self):
        metrics = ("GlobalInstanceId, KernelInfoId, GpuTime[ns], XVE_ACTIVE[%]\n"
                   "1, 0, 1, 90\n1, 0, 2, 80\n2, 0, 3, 70\n")
        frame = self.read(metrics, 'KernelInfoId, Kernel\n0, "GEMM"\n')
        self.assertEqual(frame["Kernel"].tolist(), ["GEMM"] * 3)
        self.assertEqual(frame["GlobalInstanceId"].tolist(), [1, 1, 2])
        self.assertEqual(frame["XVE_ACTIVE[%]"].tolist(), [90, 80, 70])

    def test_unparsable_banner_keeps_the_device(self):
        # As before the split: a banner whose number does not parse continues the
        # device before it, in the metrics and the kernel info file alike.
        metrics = (
            "\n=== Device #1 Metrics ===\n"
            "GlobalInstanceId, KernelInfoId, GpuTime[ns]\n1, 1, 10\n"
            "\n=== Device #x Metrics ===\n"
            "GlobalInstanceId, KernelInfoId, GpuTime[ns]\n2, 2, 20\n"
        )
        kernelinfo = (
            "\n=== Device #1 Metrics ===\n"
            'KernelInfoId, Kernel\n1, "first"\n'
            "\n=== Device #x Metrics ===\n"
            'KernelInfoId, Kernel\n2, "second"\n'
        )
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "metrics_0.csv").write_text(metrics)
            (Path(directory) / "kernelinfo_0.csv").write_text(kernelinfo)
            path = str(Path(directory) / "metrics_0.csv")
            sections = app.apm.ScanDeviceSections(path)
            self.assertEqual([section[0] for section in sections], [1, 1])
            frame = app.apm.ReadMetricFrame(path, *sections[1][1:3], "time", 1)
            self.assertEqual(frame["Kernel"].dropna().tolist(), ["second"])

    def test_classify_header_row(self):
        # Only the metrics table headers; kernel info headers open no metrics table.
        for row in ("Pid,KernelId,Source,Offset\n", " Pid , KernelId , Source \n"):
            self.assertEqual(app.apm.ClassifyHeaderRow(row), "stall", row)
        for row in ("GlobalInstanceId, KernelInfoId, GpuTime[ns]\n", "GlobalInstanceId ,KernelInfoId,X\n"):
            self.assertEqual(app.apm.ClassifyHeaderRow(row), "time", row)
        for row in ("Pid,KernelId,Kernel\n", "Kernel, GlobalInstanceId\n", "KernelInfoId, Kernel\n",
                    "Source,Offset\n", "\n", "pid,kernelid,source\n"):
            self.assertIsNone(app.apm.ClassifyHeaderRow(row), row)

    def test_no_sections(self):
        with self.assertRaises(ValueError):
            self.read("nothing here\n")

    def read_frames(self, files, name):
        """apm's frame of every device in files[name], with the other files beside it."""
        with tempfile.TemporaryDirectory() as directory:
            for file_name, source in files.items():
                (Path(directory) / file_name).write_text(source)
            path = str(Path(directory) / name)
            frames = [app.apm.ReadMetricFrame(path, header, last, kind, device)
                      for device, header, last, kind in app.apm.ScanDeviceSections(path)]
            return app.pd.concat(frames, ignore_index=True, sort=False)

    def test_split_stall_frame(self):
        metrics = (
            'Pid,KernelId,Source,Offset,Instruction,Dependency,Active[Events],SbidStall[Events]\n'
            '7,1,"gemm.cl:12",0x00000080,"mov r1, r2","NA",1,2\n'
            '7,2,"NA",0x000001a8,"unknown","NA",0,5\n'
        )
        kernelinfo = 'Pid,KernelId,Kernel\n7,1,"GEMM"\n7,2,"COPY"\n'
        frame = self.read_frames({"metrics_0.csv": metrics, "kernelinfo_0.csv": kernelinfo}, "metrics_0.csv")
        self.assertEqual(list(frame.columns), ["Kernel", "Pid", "KernelId", "Source", "Offset", "Instruction",
                                               "Dependency", "Active[Events]", "SbidStall[Events]"])
        self.assertEqual(frame["Kernel"].tolist(), ["GEMM", "COPY"])
        self.assertEqual(frame["Instruction"].tolist(), ["mov r1, r2", "unknown"])
        self.assertEqual(frame["Active[Events]"].tolist(), [1, 0])
        self.assertEqual(str(frame["SbidStall[Events]"].dtype), "int64")

    def test_split_query_of_two_legacy_devices(self):
        # Kernel "gemm" runs twice with other group counts: two kernel info rows (ids 0 and 2),
        # each with its full name. The memory copy's size is part of its name. Ids are unique
        # across the devices of the one legacy file.
        metrics = (
            "\n=== Device #0 Metrics ===\n"
            "GlobalInstanceId, KernelInfoId, SubDeviceId, GpuTime[ns], CounterA[%]\n"
            "1, 0, 0, 10, 1.5\n1, 0, 1, 11, 2.5\n"
            "3, 1, 0, 12, 3.5\n3, 1, 1, 13, 4.5\n"
            "4, 2, 0, 14, 5.5\n4, 2, 1, 15, 6.5\n"
            "5, 0, 0, 16, 7.5\n5, 0, 1, 17, 8.5\n"
            "\n=== Device #1 Metrics ===\n"
            "GlobalInstanceId, KernelInfoId, GpuTime[ns], CounterB[%]\n"
            "2, 3, 20, 99\n"
        )
        kernelinfo = (
            "\n=== Device #0 Metrics ===\n"
            "KernelInfoId, Kernel\n"
            '0, "gemm(int, float)[SIMD16 {56; 1; 1} {64; 8; 1}]"\n'
            '1, "zeCommandListAppendMemoryCopy(M2D)[4096]"\n'
            '2, "gemm(int, float)[SIMD16 {28; 2; 1} {64; 8; 1}]"\n'
            "\n=== Device #1 Metrics ===\n"
            'KernelInfoId, Kernel\n3, "barrier"\n'
        )
        frame = self.read_frames({"out.metrics.123.txt": metrics, "out.kernelinfo.123.txt": kernelinfo},
                                 "out.metrics.123.txt")
        gemm56 = "gemm(int, float)[SIMD16 {56; 1; 1} {64; 8; 1}]"
        gemm28 = "gemm(int, float)[SIMD16 {28; 2; 1} {64; 8; 1}]"
        copy = "zeCommandListAppendMemoryCopy(M2D)[4096]"
        nan = "-"
        # Each instance is ended by an all-NaN row (here "-").
        self.assertEqual(frame["Kernel"].fillna(nan).tolist(),
                         [gemm56, gemm56, nan, copy, copy, nan, gemm28, gemm28, nan, gemm56, gemm56, nan,
                          "barrier", nan])
        self.assertEqual(frame["GlobalInstanceId"].dropna().tolist(), [1, 1, 3, 3, 4, 4, 5, 5, 2])
        self.assertEqual(frame["SubDeviceId"].dropna().tolist(), [0, 1] * 4)
        self.assertEqual(frame["CounterA[%]"].dropna().tolist(), [1.5, 2.5, 3.5, 4.5, 5.5, 6.5, 7.5, 8.5])
        self.assertEqual(frame["CounterB[%]"].dropna().tolist(), [99])
        self.assertNotIn("KernelInfoId", frame.columns)

    def test_split_time_with_idle(self):
        # Idle samples: "NoKernel". No SIMD width: the name has the group size alone.
        metrics = (
            "GlobalInstanceId, KernelInfoId, QueryBeginTime, XVE_ACTIVE[%]\n"
            "1000001, 0, 5, 0\n1, 1, 6, 90\n1, 1, 7, 80\n"
        )
        kernelinfo = 'KernelInfoId, Kernel\n0, "NoKernel"\n1, "k[{2; 1; 1} {8; 1; 1}]"\n'
        frame = self.read_frames({"metrics_0.csv": metrics, "kernelinfo_0.csv": kernelinfo}, "metrics_0.csv")
        nan = "-"  # the all-NaN row ending each instance
        self.assertEqual(list(frame.columns), ["Kernel", "GlobalInstanceId", "QueryBeginTime", "XVE_ACTIVE[%]"])
        self.assertEqual(frame["Kernel"].fillna(nan).tolist(),
                         ["NoKernel", nan, "k[{2; 1; 1} {8; 1; 1}]", "k[{2; 1; 1} {8; 1; 1}]", nan])
        self.assertEqual(frame["QueryBeginTime"].dropna().tolist(), [5, 6, 7])
        self.assertEqual(frame["XVE_ACTIVE[%]"].dropna().tolist(), [0, 90, 80])

    def test_split_legacy_devices_have_their_own_kernel_info_ids(self):
        # The same kernel on two devices: one row, and one id, per device.
        metrics = (
            "\n=== Device #0 Metrics ===\n"
            "GlobalInstanceId, KernelInfoId, GpuTime[ns]\n1, 0, 10\n"
            "\n=== Device #1 Metrics ===\n"
            "GlobalInstanceId, KernelInfoId, GpuTime[ns]\n2, 1, 20\n"
        )
        kernelinfo = (
            "\n=== Device #0 Metrics ===\n"
            'KernelInfoId, Kernel\n0, "zero"\n'
            "\n=== Device #1 Metrics ===\n"
            'KernelInfoId, Kernel\n1, "one"\n'
        )
        frame = self.read_frames({"out.metrics.1.txt": metrics, "out.kernelinfo.1.txt": kernelinfo},
                                 "out.metrics.1.txt")
        self.assertEqual(frame["Kernel"].dropna().tolist(), ["zero", "one"])
        self.assertEqual(frame["GpuTime[ns]"].dropna().tolist(), [10, 20])

    def test_read_metrics_names_legacy_split_kernels(self):
        # The dashboard must pick each device's kernel info section, not the one before any banner.
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "out.metrics.1.txt").write_text(
                "\n=== Device #0 Metrics ===\n"
                "GlobalInstanceId, KernelInfoId, GpuTime[ns]\n1, 0, 10\n")
            (Path(directory) / "out.kernelinfo.1.txt").write_text(
                "\n=== Device #0 Metrics ===\n"
                'KernelInfoId, Kernel\n0, "zero"\n')
            frame = app.read_metrics(str(Path(directory) / "out.metrics.1.txt"))
        self.assertEqual(frame["Kernel"].tolist(), ["zero"])

    def test_split_without_kernel_info(self):
        frame = self.read_frames(
            {"metrics_0.csv": "GlobalInstanceId, KernelInfoId, GpuTime[ns]\n1, 4, 10\n"},
            "metrics_0.csv")
        self.assertEqual(frame["Kernel"].dropna().tolist(), ["unknown"])
        self.assertEqual(list(frame.columns), ["Kernel", "GlobalInstanceId", "GpuTime[ns]"])

    def test_classify_split_header_row(self):
        self.assertEqual(app.apm.ClassifyHeaderRow("Pid,KernelId,Source,Offset\n"), "stall")
        self.assertEqual(app.apm.ClassifyHeaderRow("GlobalInstanceId, KernelInfoId, GpuTime[ns]\n"), "time")
        self.assertIsNone(app.apm.ClassifyHeaderRow("GlobalInstanceId, KernelInfoId\n"))

    def test_pre_split_report_is_named(self):
        with tempfile.TemporaryDirectory() as directory:
            for header in ("Kernel, GlobalInstanceId, GpuTime[ns]", "Kernel,Pid,KernelId,Source"):
                path = Path(directory) / "old.metrics.1.csv"
                path.write_text(f"\n=== Device #0 Metrics ===\n{header}\n\"k\", 1, 10\n")
                self.assertIn("earlier vtune-lite", app.apm.PreSplitFormatError(path))
                with self.assertRaisesRegex(ValueError, "earlier vtune-lite"):
                    app.read_metrics(path)
            path.write_text("GlobalInstanceId, KernelInfoId, GpuTime[ns]\n1, 4, 10\n")
            self.assertIsNone(app.apm.PreSplitFormatError(path))

    def test_kernel_info_path(self):
        for metrics, kernelinfo in (("r/metrics/metrics_0.csv", "r/metrics/kernelinfo_0.csv"),
                                    ("metrics.csv", "kernelinfo.csv"),
                                    ("metrics_run.metrics.12.3.txt", "metrics_run.kernelinfo.12.3.txt")):
            self.assertEqual(app.apm.KernelInfoPath(metrics), Path(kernelinfo))

if __name__ == "__main__":
    unittest.main()