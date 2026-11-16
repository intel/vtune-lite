import json
import sys
import tempfile
import unittest
from unittest.mock import mock_open, patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "metrics"))
import perfdashboard as app


class DataTest(unittest.TestCase):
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

    def read(self, source):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metrics.csv"
            path.write_text(source)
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

    def test_stall_sections(self):
        source = (
            '\nKernel,Pid,KernelId\n"GEMM",7,1\n'
            'Source,Offset,Instruction,Dependency,Active[Events],SbidStall[Events]\n'
            '"gemm.cl:12",0x00000080,"mov (1|M0) r1.0<1>:ud r0.0<0;1,0>:ud","NA",1,2\n'
            '\nKernel,Pid,KernelId\n"GEMM",7,2\n'
            'Source,Offset,Instruction,Dependency,Active[Events],SbidStall[Events]\n'
            '"NA",0x000001a8,"unknown","NA",0,5\n'
        )
        frame = self.read(source)
        self.assertEqual(frame["KernelId"].tolist(), [1, 2])
        self.assertEqual(frame["Instruction"].tolist(), ["mov (1|M0) r1.0<1>:ud r0.0<0;1,0>:ud", "unknown"])
        self.assertEqual(app.fmt_ip(frame.loc[1, "Offset"]), "0x01a8")
        self.assertEqual(frame["SbidStall[Events]"].tolist(), [2, 5])
        chart = app.build_eu_stall_chart(frame)
        self.assertEqual(len(chart.children), 2)

    def test_stall_sections_with_spaces(self):
        source = (
            '\nKernel, Pid, KernelId\n"GEMM", 7, 1\n'
            'Source, Offset, Instruction, Dependency, Active[Events], SbidStall[Events]\n'
            '"gemm.cl:12", 0x00000080, "mov (1|M0) r1.0<1>:ud r0.0<0;1,0>:ud", "NA", 1, 2\n'
        )
        frame = self.read(source)
        self.assertEqual(frame["Pid"].tolist(), [7])
        self.assertEqual(frame["KernelId"].tolist(), [1])
        self.assertEqual(frame["Instruction"].tolist(), ["mov (1|M0) r1.0<1>:ud r0.0<0;1,0>:ud"])
        self.assertEqual(frame["SbidStall[Events]"].tolist(), [2])

    def test_classify_header_row(self):
        for row in ("Kernel,Pid,KernelId\n", "Kernel, Pid, KernelId\n", " Kernel , Pid , KernelId \n"):
            self.assertEqual(app.apm.ClassifyHeaderRow(row), "stall", row)
        for row in ("Kernel, GlobalInstanceId\n", "Kernel ,GlobalInstanceId\n"):
            self.assertEqual(app.apm.ClassifyHeaderRow(row), "time", row)
        for row in ("Kernel\n", "Source,Offset\n", "\n", "kernel,pid,kernelid\n"):
            self.assertIsNone(app.apm.ClassifyHeaderRow(row), row)

    def test_query_sections_of_two_devices(self):
        source = (
            "\n=== Device #0 Metrics ===\n\n"
            'Kernel, GlobalInstanceId\n"kernel,one", 1\nSubDeviceId, GpuTime[ns], CounterA[%]\n'
            "0, 10, 1.5\n1, 11, 2.5\n"
            "\n=== Device #1 Metrics ===\n\n"
            'Kernel, GlobalInstanceId\n"second", 2\nSubDeviceId, GpuTime[ns], CounterB[%]\n0, 20, 99\n'
        )
        frame = self.read(source)
        self.assertEqual(frame["Kernel"].tolist(), ["kernel,one", "kernel,one", "second"])
        self.assertEqual(frame["GlobalInstanceId"].tolist(), [1, 1, 2])
        self.assertEqual(frame["SubDeviceId"].tolist(), [0, 1, 0])
        self.assertEqual(frame["CounterA[%]"].tolist()[:2], [1.5, 2.5])
        self.assertEqual(frame.loc[2, "CounterB[%]"], 99)
        self.assertTrue(app.pd.isna(frame.loc[2, "CounterA[%]"]))

    def test_time_sections_drop_instance_separators(self):
        source = (
            'Kernel, GlobalInstanceId\n"GEMM", 1\nGpuTime[ns], XVE_ACTIVE[%]\n1, 90\n2, 80\n'
            'Kernel, GlobalInstanceId\n"GEMM", 2\nGpuTime[ns], XVE_ACTIVE[%]\n3, 70\n'
        )
        frame = self.read(source)
        self.assertEqual(frame["GlobalInstanceId"].tolist(), [1, 1, 2])
        self.assertEqual(frame["XVE_ACTIVE[%]"].tolist(), [90, 80, 70])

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

    def assert_split_matches_sections(self, sections, metrics, kernelinfo, name="metrics_0.csv"):
        expected = self.read_frames({"metrics.csv": sections}, "metrics.csv")
        actual = self.read_frames({name: metrics, name.replace("metrics", "kernelinfo"): kernelinfo}, name)
        app.pd.testing.assert_frame_equal(actual, expected)
        return actual

    def test_split_stall_matches_sections(self):
        sections = (
            '\nKernel,Pid,KernelId\n"GEMM",7,1\n'
            'Source,Offset,Instruction,Dependency,Active[Events],SbidStall[Events]\n'
            '"gemm.cl:12",0x00000080,"mov r1, r2","NA",1,2\n'
            '\nKernel,Pid,KernelId\n"COPY",7,2\n'
            'Source,Offset,Instruction,Dependency,Active[Events],SbidStall[Events]\n'
            '"NA",0x000001a8,"unknown","NA",0,5\n'
        )
        metrics = (
            'Pid,KernelId,Source,Offset,Instruction,Dependency,Active[Events],SbidStall[Events]\n'
            '7,1,"gemm.cl:12",0x00000080,"mov r1, r2","NA",1,2\n'
            '7,2,"NA",0x000001a8,"unknown","NA",0,5\n'
        )
        kernelinfo = 'Kernel,Pid,KernelId\n"GEMM",7,1\n"COPY",7,2\n'
        frame = self.assert_split_matches_sections(sections, metrics, kernelinfo)
        self.assertEqual(frame["Kernel"].tolist(), ["GEMM", "COPY"])

    def test_split_query_of_two_legacy_devices_matches_sections(self):
        # Kernel 5 runs twice with other group counts: one kernel info row, two full names.
        # Kernel 2 is a memory copy, whose size is its launch shape.
        sections = (
            "\n=== Device #0 Metrics ===\n"
            '\nKernel, GlobalInstanceId\n"gemm(int, float)[SIMD16 {56; 1; 1} {64; 8; 1}]", 1\n'
            "SubDeviceId, GpuTime[ns], CounterA[%]\n"
            "0, 10, 1.5\n1, 11, 2.5\n"
            '\nKernel, GlobalInstanceId\n"zeCommandListAppendMemoryCopy(M2D)[4096]", 3\n'
            "SubDeviceId, GpuTime[ns], CounterA[%]\n"
            "0, 12, 3.5\n1, 13, 4.5\n"
            '\nKernel, GlobalInstanceId\n"gemm(int, float)[SIMD16 {28; 2; 1} {64; 8; 1}]", 4\n'
            "SubDeviceId, GpuTime[ns], CounterA[%]\n"
            "0, 14, 5.5\n1, 15, 6.5\n"
            "\n=== Device #1 Metrics ===\n"
            '\nKernel, GlobalInstanceId\n"barrier", 2\nGpuTime[ns], CounterB[%]\n20, 99\n'
        )
        metrics = (
            "\n=== Device #0 Metrics ===\n"
            "GlobalInstanceId, KernelId, LaunchShape, SubDeviceId, GpuTime[ns], CounterA[%]\n"
            '1, 5, "{56; 1; 1}", 0, 10, 1.5\n1, 5, "{56; 1; 1}", 1, 11, 2.5\n'
            '3, 2, "4096", 0, 12, 3.5\n3, 2, "4096", 1, 13, 4.5\n'
            '4, 5, "{28; 2; 1}", 0, 14, 5.5\n4, 5, "{28; 2; 1}", 1, 15, 6.5\n'
            "\n=== Device #1 Metrics ===\n"
            "GlobalInstanceId, KernelId, LaunchShape, GpuTime[ns], CounterB[%]\n"
            '2, 9, "", 20, 99\n'
        )
        kernelinfo = (
            "\n=== Device #0 Metrics ===\n"
            "KernelId, Kernel, Shape\n"
            '5, "gemm(int, float)", "SIMD16 {64; 8; 1}"\n'
            '2, "zeCommandListAppendMemoryCopy(M2D)", ""\n'
            "\n=== Device #1 Metrics ===\n"
            'KernelId, Kernel, Shape\n9, "barrier", ""\n'
        )
        self.assert_split_matches_sections(sections, metrics, kernelinfo,
                                           name="out.metrics.123.txt")

    def test_split_time_with_idle_matches_sections(self):
        # Idle samples: kernel id 0, "NoKernel". No SIMD width: the group size alone.
        sections = (
            '\nKernel, GlobalInstanceId\n"NoKernel", 1000001\nQueryBeginTime, XVE_ACTIVE[%]\n5, 0\n'
            '\nKernel, GlobalInstanceId\n"k {2; 1; 1} {8; 1; 1}]", 1\nQueryBeginTime, XVE_ACTIVE[%]\n'
            "6, 90\n7, 80\n"
        )
        metrics = (
            "GlobalInstanceId, KernelId, LaunchShape, QueryBeginTime, XVE_ACTIVE[%]\n"
            '1000001, 0, "", 5, 0\n1, 3, "{2; 1; 1}", 6, 90\n1, 3, "{2; 1; 1}", 7, 80\n'
        )
        kernelinfo = 'KernelId, Kernel, Shape\n0, "NoKernel", ""\n3, "k", "{8; 1; 1}"\n'
        self.assert_split_matches_sections(sections, metrics, kernelinfo)

    def test_split_legacy_devices_keep_their_own_kernel_names(self):
        # Kernel info is per device: both devices have a kernel 1, of other names.
        metrics = (
            "\n=== Device #0 Metrics ===\n"
            'GlobalInstanceId, KernelId, LaunchShape, GpuTime[ns]\n1, 1, "", 10\n'
            "\n=== Device #1 Metrics ===\n"
            'GlobalInstanceId, KernelId, LaunchShape, GpuTime[ns]\n1, 1, "", 20\n'
        )
        kernelinfo = (
            "\n=== Device #0 Metrics ===\n"
            'KernelId, Kernel, Shape\n1, "zero", ""\n'
            "\n=== Device #1 Metrics ===\n"
            'KernelId, Kernel, Shape\n1, "one", ""\n'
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
                'GlobalInstanceId, KernelId, LaunchShape, GpuTime[ns]\n1, 1, "", 10\n')
            (Path(directory) / "out.kernelinfo.1.txt").write_text(
                "\n=== Device #0 Metrics ===\n"
                'KernelId, Kernel, Shape\n1, "zero", ""\n')
            frame = app.read_metrics(str(Path(directory) / "out.metrics.1.txt"))
        self.assertEqual(frame["Kernel"].tolist(), ["zero"])

    def test_split_without_kernel_info(self):
        frame = self.read_frames(
            {"metrics_0.csv": 'GlobalInstanceId, KernelId, LaunchShape, GpuTime[ns]\n1, 4, "", 10\n'},
            "metrics_0.csv")
        self.assertEqual(frame["Kernel"].dropna().tolist(), ["unknown"])
        self.assertEqual(list(frame.columns), ["Kernel", "GlobalInstanceId", "GpuTime[ns]"])

    def test_full_kernel_name(self):
        name = app.apm.FullKernelName
        self.assertEqual(name("k", "SIMD16 {64; 8; 1}", "{56; 1; 1}"), "k[SIMD16 {56; 1; 1} {64; 8; 1}]")
        self.assertEqual(name("k", "SIMD_ANY {1; 1; 1}", "{2; 1; 1}"), "k[SIMD_ANY {2; 1; 1} {1; 1; 1}]")
        self.assertEqual(name("k", "{8; 1; 1}", "{2; 1; 1}"), "k {2; 1; 1} {8; 1; 1}]")
        self.assertEqual(name("copy", "", "4096"), "copy[4096]")
        self.assertEqual(name("barrier", "", ""), "barrier")

    def test_classify_split_header_row(self):
        self.assertEqual(app.apm.ClassifyHeaderRow("Pid,KernelId,Source,Offset\n"), "stall")
        self.assertEqual(app.apm.ClassifyHeaderRow("GlobalInstanceId, KernelId, LaunchShape, GpuTime[ns]\n"), "time")
        self.assertIsNone(app.apm.ClassifyHeaderRow("GlobalInstanceId, KernelId, LaunchShape\n"))

    def test_kernel_info_path(self):
        for metrics, kernelinfo in (("r/metrics/metrics_0.csv", "r/metrics/kernelinfo_0.csv"),
                                    ("metrics.csv", "kernelinfo.csv"),
                                    ("metrics_run.metrics.12.3.txt", "metrics_run.kernelinfo.12.3.txt")):
            self.assertEqual(app.apm.KernelInfoPath(metrics), Path(kernelinfo))

if __name__ == "__main__":
    unittest.main()