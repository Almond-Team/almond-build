"""Verify one optional testing or benchmarking dependency on the Windows fixture."""

import argparse
import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from verify_windows import ROOT

from almond_build.integrations.conan_graph import Conan, graph_error, package_records, profiles, read_json, run_logged, write_json
from almond_build.integrations.windows import SetupError
from almond_build.integrations.xmake_config import xmake_environment


SOURCE = ROOT / "examples/qualification/optional"
PROBES = ("base", "rapidcheck", "catch2", "snitch", "trompeloeil", "fakeit", "nanobench", "catch2_benchmark", "celero")


def dependency_arguments(args):
    arguments = [*profiles(args.profile_dir),
                 *([] if args.probe == "base" else ["-o:h", f"&:probe={args.probe}"]),
                 "--no-remote" if args.offline else "--remote=conancenter"]
    if args.probe not in {"rapidcheck", "catch2", "catch2_benchmark", "snitch", "celero"}:
        return arguments

    profile = read_json(args.profile_dir / "selection.json")
    vs = Path(profile["linker_path"]).parents[7]
    ninja = vs / "Common7/IDE/CommonExtensions/Microsoft/CMake/Ninja/ninja.exe"
    if not ninja.is_file():
        installed = shutil.which("ninja")
        if not installed:
            raise SetupError("Optional CMake dependency recipes require an installed Ninja executable.")
        ninja = Path(installed).resolve()
    variables = json.dumps({"CMAKE_MAKE_PROGRAM": ninja.as_posix()})
    return [*arguments, "-c:h", "tools.cmake.cmaketoolchain:generator=Ninja",
            "-c:h", f"tools.cmake.cmaketoolchain:extra_variables={variables}"]


def run_probe(exe, name, report, env):
    command = [exe]
    filename = "run.log"
    if name == "rapidcheck":
        env = {**env, "RC_PARAMS": "seed=716542 max_success=32"}
        runs = [run_logged(command, report / name, env=env) for name in ("run.log", "replay.log")]
        first, replay = (re.findall(r"^case=(-?\d+)\s*$", run.stdout, re.MULTILINE) for run in runs)
        if len(first) != 32 or len(set(first)) <= 1 or first != replay:
            raise SetupError("RapidCheck did not reproduce all generated cases for the same seed.")
        return {"seed": 716542, "cases": list(map(int, first)), "replay": "replay.log"}

    if name in {"catch2", "snitch"}:
        xml = report / f"{name}.xml"
        reporter = "junit" if name == "catch2" else "xml"
        run_logged([*command, "--reporter", reporter, "-o", xml], report / filename, env=env)
        tree = ET.parse(xml)
        tag = "testcase" if name == "catch2" else "TestCase"
        if not any(case.get("name") == "square qualification" for case in tree.iter(tag)):
            raise SetupError(f"The {name} report did not include the expected test case. See {xml}.")
        return {"report": xml.name, "format": reporter}

    if name == "catch2_benchmark":
        command += ["--benchmark-samples", "5", "--benchmark-resamples", "1000"]
    result = run_logged(command, report / filename, env=env)
    if name in {"nanobench", "catch2_benchmark", "celero"} and "SumSquares" not in result.stdout:
        raise SetupError(f"{name} did not report the microbenchmark. See {report / filename}.")
    return {"report": filename}


def verify(args):
    workspace = args.work / "s"
    report = args.work / "report"
    shutil.copytree(SOURCE, workspace)
    conan = Conan(args.conan_home or args.work / "c", xmake_root=args.work / "xg")
    conan.run("export", ROOT / "conan/almond-build", "--no-remote", log=report / "export.log")
    arguments = dependency_arguments(args)
    lock = args.lockfile or SOURCE / "conan.lock"
    if args.create_lock:
        lock = report / "conan.lock"
        conan.run("lock", "create", workspace, *arguments, "--lockfile=", "--lockfile-out", lock,
                  log=report / "lock.log")
    arguments += ["--lockfile", lock]
    conan.run("build", workspace, *arguments, "--build=missing", "-of", workspace,
              log=report / "conan-build.log")
    graph = conan.graph(workspace, arguments, report / "conan-graph.json")
    packages = package_records(graph)
    expected = args.probe.removesuffix("_benchmark")
    host = [row for row in packages if row["context"] == "host"]
    if graph_error(graph) or (args.probe == "base" and host) or (
        args.probe != "base" and not any(row["full_reference"] and row["reference"].split("/")[0] == expected
                                         for row in host)
    ):
        raise SetupError(f"Unexpected optional dependency graph. See {report}.")
    metadata = workspace / "build/conan"
    prepared, env = xmake_environment(metadata)
    exe = Path(prepared["builddir"]) / "optional_probe.exe"
    result = run_probe(exe, args.probe, report, env)
    write_json(report / "probe.json", {"probe": args.probe, "configuration": prepared["key"],
                                     "packages": packages, **result})
    print(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", choices=PROBES, default="base")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--profile-dir", type=Path, required=True)
    parser.add_argument("--conan-home", type=Path)
    lock = parser.add_mutually_exclusive_group()
    lock.add_argument("--lockfile", type=Path)
    lock.add_argument("--create-lock", action="store_true", help="Resolve a new lock in the qualification output")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.profile_dir = args.profile_dir.resolve()
        verify(args)
    except (OSError, ValueError, SetupError, ET.ParseError, subprocess.SubprocessError) as error:
        print(f"verify-optional: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
