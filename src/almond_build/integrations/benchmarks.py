"""Run Google Benchmark, compare local series, and generate offline HTML."""

import argparse
import hashlib
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from almond_build.benchmark_series import compare, incompatibilities, normalize, positive, validate
from almond_build.integrations.conan_graph import read_json, run_logged, write_json
from almond_build.integrations.tools import PROJECT_ROOT
from almond_build.integrations.windows import SetupError
from almond_build.resources import asset_root

REQUIREMENTS = asset_root() / "config/benchmark-report-requirements.txt"
DEFAULT_HISTORY = PROJECT_ROOT / "build/benchmarks/history"
MEASUREMENT_PROFILE = asset_root() / "config/benchmark-measurement.json"


def plotly_cache():
    digest = hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()[:16]
    return PROJECT_ROOT / "build/tools/benchmark-report" / digest


def prepare_plotly():
    target = plotly_cache()
    if not (target / "plotly").is_dir():
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="prepare-", dir=target.parent) as temp:
            staged = Path(temp) / "packages"
            run_logged([sys.executable, "-m", "pip", "install", "--no-cache-dir", "--disable-pip-version-check",
                        "--no-input", "--require-hashes", "--only-binary=:all:", "-r", REQUIREMENTS,
                        "--target", staged], target.parent / "install.log")
            if not (target / "plotly").is_dir():
                staged.rename(target)
    print(target)


def html_report(path, current, baseline, summary):
    from almond_build.benchmark_html import render

    directory = plotly_cache()
    if not (directory / "plotly").is_dir():
        raise SetupError("Prepare the pinned report dependencies with scripts/benchmarks.py prepare-report.")
    sys.path.insert(0, str(directory))
    try:
        render(path, current, baseline, summary)
    finally:
        sys.path.remove(str(directory))


def named_baseline(history, name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name):
        raise SetupError(f"Invalid baseline name {name!r}.")
    return history / "baselines" / f"{name}.json"


def previous(history, current):
    candidates = []
    for path in (history / "runs").glob("*.json"):
        baseline = read_json(path)
        if baseline["date"] <= current["date"]:
            candidates.append((baseline["date"], path, baseline))
    for _, path, baseline in sorted(candidates, reverse=True):
        if not incompatibilities(current, baseline):
            return path
    return None


def print_summary(summary):
    if summary["incompatibilities"]:
        print("Incomparable benchmarks: " + ", ".join(summary["incompatibilities"]))
    elif summary["baseline_date"]:
        print(f"Baseline {summary['baseline_date']} (noise threshold +/-{summary['noise_percent']:g}%)")
    else:
        print("No comparable baseline selected.")
    for name, result in summary["cases"].items():
        row = f"{name}: mean {result['mean_ns']:.3f} ns/op, median {result['median_ns']:.3f} ns/op"
        if result["std_ns"] is not None:
            row += f", std {result['std_ns']:.3f} ns/op, var {result['variance_ns2']:.3f} ns^2/op^2"
        if shift := result.get("change"):
            low, high = shift["confidence95_percent"]
            row += f", {shift['percent']:+.2f}% [{low:+.2f}%, {high:+.2f}%] ({shift['verdict']})"
        print(row)


def collect(args):
    binary = args.binary.resolve(strict=True)
    selection = read_json(args.selection)
    if args.kind == "measurement":
        policy = read_json(MEASUREMENT_PROFILE)
        if selection["mode"] != policy["mode"]:
            raise SetupError(f"The measurement profile requires build mode {policy['mode']}.")
    else:
        policy = {"warmup_seconds": 0.25, "min_seconds": 0.10, "repetitions": 15}
    warmup = args.warmup if args.warmup is not None else policy["warmup_seconds"]
    minimum = args.min_seconds if args.min_seconds is not None else policy["min_seconds"]
    repetitions = args.repetitions if args.repetitions is not None else policy["repetitions"]
    if not positive(warmup) or not positive(minimum) or repetitions < (1 if args.kind == "hosted-smoke" else 2):
        raise SetupError("Select positive durations and enough repetitions for the measurement kind.")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    raw = output / "google-benchmark.json"
    command = [
        binary, f"--benchmark_min_time={minimum:g}s", f"--benchmark_min_warmup_time={warmup:g}",
        f"--benchmark_repetitions={repetitions}", "--benchmark_report_aggregates_only=false",
        "--benchmark_display_aggregates_only=false", "--benchmark_out_format=json", f"--benchmark_out={raw}",
    ]
    run_logged(command, output / "run.log", cwd=binary.parent)
    series = normalize(read_json(raw), selection, binary, {
        "kind": args.kind, "testbed": args.testbed, "builder": args.builder, "isa": args.isa,
        "backend": args.backend, "warmup_seconds": warmup, "min_seconds": minimum, "repetitions": repetitions,
    })
    if args.baseline:
        baseline_path = named_baseline(args.history, args.baseline)
    else:
        baseline_path = previous(args.history, series) if args.kind != "hosted-smoke" else None
    baseline = read_json(baseline_path) if baseline_path is not None else None
    summary = compare(series, baseline)
    summary["baseline_file"] = str(baseline_path.resolve()) if baseline_path else None
    write_json(output / "series.json", series)
    write_json(output / "comparison.json", summary)
    if args.html:
        html_report(output / "index.html", series, baseline, summary)
    if args.kind != "hosted-smoke":
        write_json(args.history / "runs" / f"{uuid.uuid4().hex}.json", series)
    print_summary(summary)


def save_baseline(args):
    data = read_json(args.series)
    validate(data)
    if data["measurement"]["kind"] == "hosted-smoke":
        raise SetupError("A hosted smoke run cannot become a measurement baseline.")
    path = named_baseline(args.history, args.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        file.write(args.series.read_text(encoding="utf-8"))
    print(path)


def report(args):
    current = read_json(args.series)
    baseline = read_json(args.baseline) if args.baseline else None
    summary = compare(current, baseline)
    html_report(args.output, current, baseline, summary)
    write_json(args.output.with_suffix(".json"), summary)
    print_summary(summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare-report", help="Prepare pinned Plotly wheels in the project cache")
    run = commands.add_parser("run", help="Run the harness and compare to local history")
    run.add_argument("--binary", type=Path, required=True)
    run.add_argument("--selection", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--history", type=Path, default=DEFAULT_HISTORY)
    run.add_argument("--baseline", help="Named baseline. Default is the latest comparable local run.")
    run.add_argument("--kind", choices=("local", "measurement", "hosted-smoke"), default="local")
    run.add_argument("--testbed", required=True)
    run.add_argument("--builder", choices=("xmake", "bazel"), required=True)
    run.add_argument("--backend", required=True)
    run.add_argument("--isa", required=True)
    run.add_argument("--warmup", type=float)
    run.add_argument("--min-seconds", type=float)
    run.add_argument("--repetitions", type=int)
    run.add_argument("--html", action="store_true")
    save = commands.add_parser("baseline", help="Save a named baseline")
    save.add_argument("name")
    save.add_argument("--series", type=Path, required=True)
    save.add_argument("--history", type=Path, default=DEFAULT_HISTORY)
    html = commands.add_parser("report", help="Render an existing series without rerunning the benchmark")
    html.add_argument("--series", type=Path, required=True)
    html.add_argument("--baseline", type=Path)
    html.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "prepare-report":
            prepare_plotly()
        else:
            {"run": collect, "baseline": save_baseline, "report": report}[args.command](args)
    except (SetupError, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        print(f"benchmarks: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
