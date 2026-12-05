"""Verify the official Google Benchmark adapter in a pinned Bencher source tree."""

import argparse
import os
import sys
from pathlib import Path

from verify_windows import ROOT

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.configuration import write_text
from almond_build.integrations.windows import SetupError

PROBE = """
#[test]
fn almond_latency_in_nanoseconds() {
    let baseline = <AdapterCppGoogle as crate::Adaptable>::parse(
        include_str!("../../../tool_output/cpp/google/almond-baseline.json"),
        crate::Settings::new(None, bencher_json::BmfVersion::default())).unwrap();
    let candidate = <AdapterCppGoogle as crate::Adaptable>::parse(
        include_str!("../../../tool_output/cpp/google/almond-candidate.json"),
        crate::Settings::new(None, bencher_json::BmfVersion::default())).unwrap();
    crate::adapters::test_util::validate_latency(baseline.get("Example/size:64").unwrap(), 100.0, None, None);
    crate::adapters::test_util::validate_latency(candidate.get("Example/size:64").unwrap(), 150.0, None, None);
    crate::adapters::test_util::validate_latency(baseline.get("Example/size:512").unwrap(), 300.0, None, None);
    crate::adapters::test_util::validate_latency(candidate.get("Example/size:512").unwrap(), 300.0, None, None);
}
"""


def fixture(path, small_latency):
    rows = [{"name": f"Example/size:{size}", "real_time": latency, "time_unit": unit}
            for size, latency, unit in ((64, small_latency, "ns"), (512, 0.3, "us"))]
    write_json(path, {"context": {"caches": []}, "benchmarks": rows})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Disposable Bencher v0.6.17 source tree")
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    try:
        source = args.source.resolve()
        work = args.work.resolve()
        if not source.is_relative_to(ROOT / "build"):
            raise SetupError("Use a disposable source tree under build/.")
        crate = source / "lib/bencher_adapter"
        adapter = crate / "src/adapters/cpp/google.rs"
        inputs = crate / "tool_output/cpp/google"
        fixture(inputs / "almond-baseline.json", 100.0)
        fixture(inputs / "almond-candidate.json", 150.0)
        original = adapter.read_text("utf-8")
        if PROBE not in original:
            write_text(adapter, original + PROBE)
        env = os.environ | {"CARGO_HOME": str(work / "cargo"), "CARGO_TARGET_DIR": str(work / "target"),
                            "CARGO_BUILD_JOBS": "2"}
        (work / "cargo").mkdir(parents=True, exist_ok=True)
        output = work / "adapter.log"
        run_logged(["cargo", "+stable", "test", "--locked", "-p", "bencher_adapter", "--lib",
                    "almond_latency_in_nanoseconds", "--", "--nocapture"],
                   output, cwd=source, env=env)
        if "1 passed" not in output.read_text("utf-8"):
            raise SetupError(f"Adapter qualification did not execute its test. See {output}.")
        print(output)
    except (OSError, ValueError, SetupError) as error:
        print(f"verify-bencher: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
