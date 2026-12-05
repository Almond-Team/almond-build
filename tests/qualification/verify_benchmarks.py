"""Build the Conan-backed Google Benchmark example and run both Windows binaries."""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from verify_windows import ROOT

from almond_build.integrations.conan_graph import Conan, graph_error, package_records, profiles, read_json, run_logged, write_json
from almond_build.integrations.windows import SetupError
from almond_build.integrations.xmake_config import xmake_environment

SOURCE = ROOT / "examples/qualification/benchmarking"
TARGET = "operation_benchmarks"
SIZES = {64, 512, 4096}


def build_arguments(profile, selected, offline):
    arguments = [*profiles(profile), "--lockfile", SOURCE / "conan.lock",
                 "--no-remote" if offline else "--remote=conancenter"]
    if selected["compiler"] == "clang-cl":
        vs = Path(selected["linker_path"]).parents[7]
        ninja = vs / "Common7/IDE/CommonExtensions/Microsoft/CMake/Ninja/ninja.exe"
        if not ninja.is_file():
            path = shutil.which("ninja")
            if not path:
                raise SetupError("Clang-cl benchmark dependencies require an installed Ninja.")
            ninja = Path(path)
        variables = json.dumps({"CMAKE_MAKE_PROGRAM": ninja.resolve().as_posix()})
        arguments += ["-c:h", "benchmark/*:tools.cmake.cmaketoolchain:generator=Ninja",
                      "-c:h", f"benchmark/*:tools.cmake.cmaketoolchain:extra_variables={variables}"]
    return arguments


def run_series(executable, builder, args, report, selection, env):
    output = report / builder
    result = run_logged([
        sys.executable, "-B", ROOT / "scripts/benchmarks.py", "run",
        "--binary", executable, "--builder", builder, "--selection", selection, "--output", output,
        "--history", args.history or args.work / "history", "--kind", args.kind, "--testbed", args.testbed,
        "--isa", "x86-64-baseline", "--backend", "standard-cpp",
        *(["--repetitions", args.repetitions] if args.repetitions is not None else []),
        *(["--warmup", args.warmup] if args.warmup is not None else []),
        *(["--min-seconds", args.min_seconds] if args.min_seconds is not None else []),
        *(["--html"] if args.html else []), *(["--baseline", args.baseline] if args.baseline else []),
    ], report / f"{builder}-series.log", env=env)
    print(result.stdout.strip())
    series = read_json(output / "series.json")
    if {rows[0]["size"] for rows in series["cases"].values()} != SIZES:
        raise SetupError(f"Expected all {TARGET} sizes from {builder}. See {output}.")


def verify(args):
    workspace = args.work / "s"
    report = args.work / "report"
    shutil.copytree(SOURCE, workspace)
    rule = workspace / "xmake/rules/benchmark.lua"
    rule.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "xmake/rules/benchmark.lua", rule)
    for patch in (SOURCE.parent / "builtin-bazel").glob("rules_cc-*.patch"):
        shutil.copyfile(patch, workspace / patch.name)
    selection = args.profile_dir / "selection.json"
    selected = read_json(selection)
    if selected["mode"] != "profile":
        raise SetupError("Select the Windows profile mode for benchmark qualification.")
    conan = Conan(args.conan_home or args.work / "c", xmake_root=args.work / "xg")
    conan.run("export", ROOT / "conan/almond-build", "--no-remote", log=report / "export.log")
    arguments = build_arguments(args.profile_dir, selected, args.offline)
    conan.run("build", workspace, *arguments, "--build=missing", "-of", workspace,
              log=report / "conan-build.log")
    graph = conan.graph(workspace, arguments, report / "conan-graph.json")
    packages = package_records(graph)
    if graph_error(graph) or not any(row["reference"] == "benchmark/1.10.0" and row["full_reference"]
                                     for row in packages):
        raise SetupError(f"Expected a locked benchmark package. See {report}.")
    write_json(report / "packages.json", packages)
    metadata = workspace / "build/conan"
    prepared, env = xmake_environment(metadata)
    xmake = Path(prepared["builddir"]) / f"{TARGET}.exe"
    bazel = [sys.executable, "-B", ROOT / "scripts/bazel.py", "--workspace", workspace,
             "--configuration", selection, "--conan-dir", metadata,
             "--output-user-root", args.bazel_root or args.work / "bo",
             *(["--offline"] if args.offline else []), "--"]
    try:
        run_logged([*bazel, "build", "--lockfile_mode=off", f"//:{TARGET}"],
                   report / "bazel-build.log", env=conan.env)
        folder = run_logged([*bazel, "info", "--lockfile_mode=off", "bazel-bin"],
                            report / "bazel-bin.log", env=conan.env).stdout.strip()
    finally:
        run_logged([*bazel, "shutdown"], report / "bazel-shutdown.log", env=conan.env, check=False)
    run_series(xmake, "xmake", args, report, selection, env)
    run_series(Path(folder) / f"{TARGET}.exe", "bazel", args, report, selection, env)
    print(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--profile-dir", type=Path, required=True)
    parser.add_argument("--conan-home", type=Path)
    parser.add_argument("--bazel-root", type=Path)
    parser.add_argument("--history", type=Path)
    parser.add_argument("--baseline")
    parser.add_argument("--kind", choices=("local", "measurement", "hosted-smoke"), default="local")
    parser.add_argument("--testbed", required=True)
    parser.add_argument("--warmup", type=float)
    parser.add_argument("--min-seconds", type=float)
    parser.add_argument("--repetitions", type=int)
    parser.add_argument("--html", action="store_true")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    args.work = args.work.resolve()
    args.profile_dir = args.profile_dir.resolve()
    try:
        verify(args)
    except (SetupError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"verify-benchmarks: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
