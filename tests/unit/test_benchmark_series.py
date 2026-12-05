import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from almond_build.benchmark_series import CONFIGURATION_FIELDS, MEASUREMENT_FIELDS, compare
from almond_build.integrations.windows import SetupError


def series(latencies):
    return {
        "schema": 1, "date": "2000-01-01T00:00:00Z", "binary_sha256": "a" * 64,
        "configuration": {key: "fixture" for key in CONFIGURATION_FIELDS},
        "measurement": {
            **{key: "fixture" for key in MEASUREMENT_FIELDS}, "kind": "measurement", "repetitions": len(latencies),
            "min_seconds": 0.1, "warmup_seconds": 0.2,
        },
        "cases": {"Op/size:64": [
            {"operation": "Op", "size": 64, "threads": 1, "index": index, "iterations": 1000,
             "wall_ns": value, "cpu_ns": 0}
            for index, value in enumerate(latencies)
        ]},
    }


class BenchmarkComparisonTests(unittest.TestCase):
    def test_comparison_names_missing_metadata(self):
        baseline = series([99, 100, 101])
        broken = copy.deepcopy(baseline)
        del broken["configuration"]["sdk_version"]
        with self.assertRaisesRegex(SetupError, "sdk_version"):
            compare(baseline, broken)

    def test_reports_slowdown_with_confidence_interval(self):
        baseline = series([99, 100, 101])
        slower = series([149, 150, 151])
        slower["binary_sha256"] = "b" * 64
        comparison = compare(slower, baseline)["cases"]["Op/size:64"]["change"]
        self.assertAlmostEqual(comparison["percent"], 50)
        self.assertGreater(comparison["confidence95_percent"][0], 1)
        self.assertEqual(comparison["verdict"], "regressed")

    def test_smoke_and_a_different_machine_are_incomparable(self):
        series_a = series([99, 100, 101])
        smoke = copy.deepcopy(series_a)
        smoke["measurement"].update(kind="hosted-smoke", machine="hosted")
        summary = compare(series_a, smoke)
        self.assertIn("measurement.machine differs", summary["incompatibilities"])
        self.assertIn("hosted smoke cannot establish a performance baseline", summary["incompatibilities"])
        self.assertNotIn("change", summary["cases"]["Op/size:64"])
