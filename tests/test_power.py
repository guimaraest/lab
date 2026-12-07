import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli import power


class PowerSensorTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)

    def test_powercap_uses_top_level_zone_and_deduplicates_aliases(self):
        root = self.root / "powercap"
        manager = root / "intel-rapl"
        package = manager / "intel-rapl:0"
        core = package / "intel-rapl:0:0"
        core.mkdir(parents=True)
        root.joinpath("intel-rapl:0").symlink_to(package)
        (package / "energy_uj").write_text("1000000")
        (package / "max_energy_range_uj").write_text("100000000")
        (package / "name").write_text("package-0")
        (core / "energy_uj").write_text("250000")
        (core / "name").write_text("core")

        readings = power.LinuxPowercapMeter(roots=(root,)).snapshot()

        self.assertEqual(len(readings), 1)
        self.assertEqual(readings[0].energy_j, 1)
        self.assertEqual(readings[0].label, "package-0")

    def test_hwmon_prefers_average_and_excludes_unclassified_source_from_total(self):
        device = self.root / "hwmon0"
        device.mkdir()
        (device / "name").write_text("board")
        (device / "power1_input").write_text("12000000")
        (device / "power1_average").write_text("10000000")
        (device / "power1_label").write_text("board input")

        readings = power.LinuxHwmonMeter(self.root).snapshot()

        self.assertEqual(len(readings), 1)
        self.assertEqual(readings[0].power_w, 10)
        self.assertEqual(readings[0].label, "board input")
        self.assertFalse(readings[0].include_in_total)

    @patch("cli.power.subprocess.run")
    def test_nvidia_smi_reads_board_power(self, run):
        run.return_value = type(
            "Result",
            (),
            {
                "returncode": 0,
                "stdout": "0, 00000000:01:00.0, NVIDIA GPU, 75.5\n",
                "stderr": "",
            },
        )()

        readings = power.NvidiaSmiMeter(executable="/usr/bin/nvidia-smi").snapshot()

        self.assertEqual(len(readings), 1)
        self.assertEqual(readings[0].domain, "00000000:01:00.0")
        self.assertEqual(readings[0].power_w, 75.5)
        self.assertEqual(readings[0].scope, "gpu-board")

    def test_nvidia_smi_is_optional_when_not_installed(self):
        with patch("cli.power.shutil.which", return_value=None):
            self.assertEqual(power.NvidiaSmiMeter().snapshot(), [])

    def test_report_integrates_instantaneous_sources_and_excludes_unclassified_total(self):
        events = [
            {
                "schema_version": 1,
                "timestamp": "2026-11-30T23:59:00+00:00",
                "event": "periodic",
                "measurements": [
                    {"method": "linux-powercap", "domain": "package", "energy_j": 1000},
                    {
                        "method": "nvidia-smi",
                        "domain": "gpu0",
                        "power_w": 100,
                        "power_w_kind": "instantaneous",
                    },
                    {
                        "method": "linux-hwmon",
                        "domain": "board/power1",
                        "power_w": 20,
                        "power_w_kind": "instantaneous",
                        "include_in_total": False,
                    },
                ],
            },
            {
                "schema_version": 1,
                "timestamp": "2026-12-01T00:01:00+00:00",
                "event": "periodic",
                "measurements": [
                    {"method": "linux-powercap", "domain": "package", "energy_j": 8200},
                    {
                        "method": "nvidia-smi",
                        "domain": "gpu0",
                        "power_w": 250,
                        "power_w_kind": "instantaneous",
                    },
                    {
                        "method": "linux-hwmon",
                        "domain": "board/power1",
                        "power_w": 30,
                        "power_w_kind": "instantaneous",
                        "include_in_total": False,
                    },
                ],
            },
        ]
        log_path = self.root / "power.log"
        log_path.write_text("".join(json.dumps(event) + "\n" for event in events))

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            power.report_month("2026-12", path=log_path)

        self.assertEqual(output.getvalue(), output.getvalue().lower())
        self.assertIn("observed component subtotal", output.getvalue())
        self.assertIn("0.004 kwh", output.getvalue())
        self.assertIn("unclassified; excluded", output.getvalue())
        self.assertIn("0.000 kwh", output.getvalue())
        self.assertIn("not whole-system wall energy", output.getvalue())


if __name__ == "__main__":
    unittest.main()
