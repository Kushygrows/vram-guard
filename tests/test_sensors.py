import json
from pathlib import Path
from subprocess import TimeoutExpired
import unittest
from unittest.mock import Mock, patch

from support import module


class SensorTests(unittest.TestCase):
    def setUp(self):
        self.api = module("sensors")

    def test_nvidia_minimum_free_across_cards(self):
        self.assertEqual(self.api.parse("nvidia-smi", "8000\r\n 507\n"), 507)
        self.assertEqual(self.api.parse("nvidia-smi", "0\n"), 0)

    def test_amd_metric_formats(self):
        card = {"gpu": 0, "mem_usage": {"total_vram": {"value": 8192, "unit": "MB"},
                                         "used_vram": {"value": 200, "unit": "MB"}}}
        for payload in ([card], {"gpu_data": [card]}, card):
            self.assertEqual(self.api.parse("amd-smi", json.dumps(payload)), 7992)
        sample = [{"mem_usage": {"total_vram": 20, "used_vram": 7}},
                  {"mem_usage": {"free_vram": "9 MiB"}}]
        self.assertEqual(self.api.parse("amd-smi", json.dumps(sample)), 9)

    def test_rocm_bytes_not_megabytes(self):
        data = {"card0": {"VRAM Total Memory (B)": "8589934592",
                          "VRAM Total Used Memory (B)": "1073741824"}}
        self.assertEqual(self.api.parse("rocm-smi", json.dumps(data)), 7168)

    def test_bad_numbers_and_unknown_formats_are_not_pressure(self):
        for tool, raw in [("nvidia-smi", "N/A\n0"), ("nvidia-smi", "-10"),
                          ("amd-smi", '{"mem_usage":{"free_vram":true}}'),
                          ("amd-smi", '{"mem_usage":{"total_vram":4,"used_vram":5}}'),
                          ("amd-smi", '{"mem_usage":{"free_vram":"5 GB"}}'),
                          ("rocm-smi", '{}'), ("amd-smi", "null"), ("other", "0")]:
            with self.subTest(tool=tool), self.assertRaises(ValueError):
                self.api.parse(tool, raw)

    def test_real_sysfs_layout_in_memory(self):
        card = Path("card12/device")
        values = {card / "mem_info_vram_total": "4294967296\n",
                  card / "mem_info_vram_used": "2147483648\n"}
        with patch.object(Path, "glob", return_value=[card]), \
                patch.object(Path, "read_text", autospec=True, side_effect=lambda p, **k: values[p]):
            self.assertEqual(self.api.sysfs(), 2048)

    def test_in_order_discovery_failover_and_recovery(self):
        samples = {"sysfs": 17}
        calls = []

        def read(name):
            calls.append(name)
            if name not in samples:
                raise TimeoutExpired(name, 1)
            return samples[name]

        sensor = self.api.Detector(reader=read)
        self.assertEqual(sensor.sample().free_mb, 17)
        self.assertEqual(calls, ["nvidia-smi", "amd-smi", "rocm-smi", "sysfs"])
        samples.clear()
        self.assertIsNone(sensor.sample().free_mb)
        samples.update({"amd-smi": 80, "nvidia-smi": 90})
        self.assertEqual(sensor.sample(refresh=True).method, "nvidia-smi")

    def test_no_tools_no_crash(self):
        sensor = self.api.Detector(reader=Mock(side_effect=FileNotFoundError))
        sample = sensor.sample()
        self.assertEqual(sample.method, "process_only")
        self.assertIsNone(sample.free_mb)
        self.assertIn("amd-smi", sample.diagnostics)

    def test_fixed_argv_no_shell_and_no_inherited_secrets(self):
        trusted = Path.cwd() / "nvidia-smi.exe"
        with patch.object(self.api, "locate", return_value=trusted), \
                patch.object(self.api.subprocess, "run") as execute:
            execute.return_value.stdout = b"100\n"
            self.assertEqual(self.api.read_sensor("nvidia-smi"), 100)
            args, opts = execute.call_args
            self.assertEqual(args[0], [str(trusted), "--query-gpu=memory.free", "--format=csv,noheader,nounits"])
            self.assertIs(opts["shell"], False)
            self.assertLessEqual(opts["timeout"], 5)
            self.assertNotIn("HOME", opts["env"])
            if self.api.os.name == "nt":
                self.assertIn("ProgramFiles", opts["env"])
            self.assertEqual(opts["cwd"], str(trusted.parent))
            with self.assertRaises(ValueError):
                self.api.read_sensor("../other")
            self.assertEqual(execute.call_count, 1)

    def test_process_matching_never_reads_arguments(self):
        s = module("settings").Settings()
        processes = [Mock(info={"name": value}) for value in (None, "UnityHub", "blender", "BLENDER.EXE")]
        with patch("psutil.process_iter", return_value=processes) as listing:
            self.assertEqual(self.api.engines(s), ("blender.exe",))
            listing.assert_called_once_with(["name"], ad_value=None)

    def test_ambiguous_amd_or_rocm_report_is_not_a_zero(self):
        for name, raw in (("amd-smi", '{"mem_usage":{"free_vram":9000,"free_vram":0}}'),
                          ("rocm-smi", '{"card0":{"VRAM Total Memory (B)":1048576,'
                           '"VRAM Total Used Memory (B)":0,"VRAM Total Used Memory (B)":1048576}}')):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.api.parse(name, raw)

    def test_amd_and_rocm_exact_arguments(self):
        for name, data, expected in (
            ("amd-smi", b'{"gpu_data":[{"mem_usage":{"free_vram":1}}]}',
             ["metric", "--mem-usage", "--json"]),
            ("rocm-smi", b'{"card0":{"VRAM Total Memory (B)":1048576,"VRAM Total Used Memory (B)":0}}',
             ["--showmeminfo", "vram", "--json"]),
        ):
            with patch.object(self.api, "locate", return_value=Path.cwd() / name), \
                    patch.object(self.api.subprocess, "run") as execute:
                execute.return_value.stdout = data
                self.assertEqual(self.api.read_sensor(name), 1)
                self.assertEqual(execute.call_args.args[0][1:], expected)
                self.assertFalse(execute.call_args.kwargs["shell"])
