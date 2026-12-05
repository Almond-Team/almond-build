"""Run the Conan-backed qualification tests with Xmake and Bazel."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as xml
from pathlib import Path

from verify_windows import ROOT

from almond_build.compile_database import bazel_compile_database, expanded_arguments
from almond_build.integrations.conan_graph import Conan, package_records, profiles, read_json, run_logged, write_json
from almond_build.integrations.tools import DEFAULT_MANIFEST
from almond_build.integrations.windows import SetupError
from almond_build.integrations.xmake_config import xmake_environment, xmake_executable
from quality import QUALITY, clang_tidy

SOURCE = ROOT / "examples/qualification/testing"
TARGET = "projection_tests"
NEGATIVE = "invalid_dimension"
TESTS = {
    ("AxisProviderContract", "ReadsExternalAxisOnce"),
    ("Differential", "MatchesEigen"),
    ("Module", "ExportsProjectionTemplate"),
    ("Projection", "ClampsToSegmentBounds"),
    ("Regression", "ScalesBySquaredAxisLength"),
}


def stage_fixture(workspace):
    shutil.copytree(SOURCE, workspace, ignore=shutil.ignore_patterns(".xmake", "__pycache__"))
    for rule in ("xmake/rules/test.lua", "bazel/rules/test.bzl"):
        (workspace / rule).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rule, workspace / rule)
    for patch in (SOURCE.parent / "builtin-bazel").glob("rules_cc-*.patch"):
        shutil.copyfile(patch, workspace / patch.name)


def test_cases(report):
    root = xml.parse(report).getroot()
    cases = root.findall(".//testcase")
    if len(cases) != len(TESTS) or any(case.find("failure") is not None or case.find("skipped") is not None
                                      for case in cases):
        raise SetupError(f"Expected all qualification tests to pass in {report}.")
    actual = {(case.get("classname"), case.get("name")) for case in cases}
    if actual != TESTS:
        raise SetupError(f"Unexpected GoogleTest cases in {report}: {sorted(actual)}")
    return sorted(".".join(name) for name in actual)


def compile_fail(command, report, workspace, env):
    result = run_logged(command, report, cwd=workspace, env=env, check=False)
    if not result.returncode:
        raise SetupError(f"{NEGATIVE} unexpectedly compiled. See {report}.")
    output = result.stdout + result.stderr
    if ("invalid_dimension.cpp" not in output or "project_segment" not in output
            or not re.search(r"C(?:2672|7602)|constraints? (?:are )?not satisfied", output)):
        raise SetupError(f"{NEGATIVE} failed for an unexpected reason. See {report}.")


def prove_regression(xmake, workspace, env, report):
    header = workspace / "include/almond/qualification/projection.hpp"
    original = header.read_text(encoding="utf-8")
    broken = original.replace("numerator / squared_length", "numerator", 1)
    if original == broken:
        raise SetupError(f"Missing regression mutation site: {header}")
    build = [xmake, "build", "-P", workspace, "-y", "-r", TARGET]
    try:
        header.write_text(broken, encoding="utf-8")
        run_logged(build, report / "regression-build.log", cwd=workspace, env=env)
        result = run_logged(
            [xmake, "run", "-P", workspace, TARGET, "--gtest_filter=Regression.ScalesBySquaredAxisLength"],
            report / "regression-run.log", cwd=workspace, env=env | {
                "GTEST_OUTPUT": f"xml:{report / 'regression.xml'}",
            }, check=False,
        )
        case = xml.parse(report / "regression.xml").find(".//testcase")
        if (not result.returncode or case is None or case.get("name") != "ScalesBySquaredAxisLength"
                or case.find("failure") is None):
            raise SetupError(f"The regression test did not detect the broken projection. See {report}.")
    finally:
        header.write_text(original, encoding="utf-8")
    run_logged(build, report / "regression-restore.log", cwd=workspace, env=env)


def analysis_inputs(database, workspace, cppstd):
    commands = {
        Path(row["directory"], row["file"]).resolve(): row for row in read_json(database)
    }
    files = [workspace / "tests" / name for name in ("projection_test.cpp", "module_test.cpp")]
    for source in files:
        row = commands.get(source)
        if row is None:
            raise SetupError(f"No compile command for {source} in {database}.")
        options = (" ".join(expanded_arguments(row["arguments"], Path(row["directory"])))
                   if "arguments" in row else row["command"])
        if (not re.search(rf"std[:=]c\+\+{cppstd}\b", options)
                or "EIGEN_MPL2_ONLY" not in options or "eigen3" not in options):
            raise SetupError(f"Compile command for {source} lacks the selected standard, define or Eigen includes.")
        if source.name == "module_test.cpp" and "-fmodule-file" not in options:
            raise SetupError(f"Compile command for {source} lacks its module input.")
    return files


def analyze(workspace, report, selection, xmake, build_env, bazel, flags, conan_env):
    tidy = clang_tidy(selection["compiler_path"], DEFAULT_MANIFEST)
    xmake_dir = report / "xmake-db"
    xmake_dir.mkdir()
    run_logged([xmake, "project", "-P", workspace, "-k", "compile_commands", xmake_dir],
               report / "xmake-compdb.log", cwd=workspace, env=build_env)
    bazel_path, action_env = bazel_compile_database(
        bazel, flags, workspace, f"//:{TARGET}", report / "bazel-db", conan_env,
    )
    for name, path, base_env, action_environments in (
        ("xmake", xmake_dir / "compile_commands.json", build_env, {}),
        ("bazel", bazel_path, conan_env, action_env),
    ):
        for source in analysis_inputs(path, workspace, selection["cppstd"]):
            run_logged([tidy, "--config-file", QUALITY / ".clang-tidy", "-p", path.parent, source],
                       report / f"{name}-tidy-{source.stem}.log", cwd=workspace,
                       env=base_env | action_environments.get(source, {}))


def clang_dependency_arguments(selection, report):
    vs_root = Path(selection["linker_path"]).parents[7]
    ninja = vs_root / "Common7/IDE/CommonExtensions/Microsoft/CMake/Ninja/ninja.exe"
    if not ninja.is_file():
        installed = shutil.which("ninja")
        ninja = Path(installed) if installed else None
    arguments = ["-pr:h", SOURCE / "clang-dependencies.profile"]
    if ninja is not None:
        run_logged([ninja, "--version"], report / "ninja-version.log")
        variables = json.dumps({"CMAKE_MAKE_PROGRAM": ninja.resolve().as_posix()})
        arguments.extend(["-c:h", f"gtest/*:tools.cmake.cmaketoolchain:extra_variables={variables}"])
    return arguments


def verify(args):
    args.work.mkdir(parents=True, exist_ok=False)
    report = args.work / "report"
    workspace = args.work / "s"
    stage_fixture(workspace)
    profile = args.profile_dir
    selection = read_json(profile / "selection.json")
    if args.analyze and selection["compiler"] != "clang-cl":
        raise SetupError("--analyze requires a clang-cl profile so Clang can load the compiled modules.")
    conan = Conan(args.conan_home or args.work / "c", xmake_root=args.work / "xg")
    conan.run("export", ROOT / "conan/almond-build", "--no-remote", log=report / "export.log")
    lock = SOURCE / "conan.lock"
    arguments = [*profiles(profile), "--no-remote" if args.offline else f"--remote={args.remote}",
                 "--lockfile", lock]
    if selection["compiler"] == "clang-cl":
        arguments.extend(clang_dependency_arguments(selection, report))
    conan.run("build", workspace, *arguments, "--build=missing", "-of", workspace,
              log=report / "conan-build.log")
    metadata = workspace / "build/conan"
    _, env = xmake_environment(metadata)
    xmake = xmake_executable(env)
    if args.prove_regression:
        prove_regression(xmake, workspace, env, report)
    xmake_report = report / "xmake.xml"
    run_logged([xmake, "test", "-P", workspace, f"{TARGET}/gtest"], report / "xmake-test.log",
               cwd=workspace, env=env | {"GTEST_OUTPUT": f"xml:{xmake_report}"})
    compile_fail([xmake, "build", "-P", workspace, "-y", NEGATIVE],
                 report / "xmake-invalid.log", workspace, env)

    bazel = [
        sys.executable, "-B", ROOT / "scripts/bazel.py", "--workspace", workspace,
        "--configuration", profile / "selection.json", "--conan-dir", metadata,
        "--output-user-root", args.bazel_root or args.work / "bo",
        *(["--offline"] if args.offline else []), "--",
    ]
    flags = ["--experimental_cpp_modules", "--lockfile_mode=off"]
    bazel_report = report / "bazel.xml"
    try:
        compile_fail([*bazel, "build", *flags, f"//:{NEGATIVE}"],
                     report / "bazel-invalid.log", workspace, conan.env)
        materialize = ["--materialize_param_files"] if args.analyze else []
        run_logged([*bazel, "test", *flags, *materialize, "--test_output=errors", f"//:{TARGET}"],
                   report / "bazel-test.log", env=conan.env)
        testlogs = run_logged([*bazel, "info", *flags, "bazel-testlogs"],
                              report / "bazel-testlogs.log", env=conan.env).stdout.strip()
        shutil.copyfile(Path(testlogs) / TARGET / "test.xml", bazel_report)
        if args.analyze:
            analyze(workspace, report, selection, xmake, env, bazel, flags, conan.env)
    finally:
        # This server belongs to the disposable workspace created by this run.
        run_logged([*bazel, "shutdown"], report / "bazel-shutdown.log", env=conan.env, check=False)

    xmake_tests = test_cases(xmake_report)
    bazel_tests = test_cases(bazel_report)
    graph = conan.graph(workspace, arguments, report / "conan-graph.json")
    records = package_records(graph)
    host = [row for row in records if row["context"] == "host"]
    if (xmake_tests != bazel_tests or {row["reference"] for row in host} != {"gtest/1.17.0", "eigen/5.0.1"}
            or any(not row["full_reference"] for row in host)):
        raise SetupError(f"Invalid test suite or Conan resolution. See {report}.")
    write_json(report / "testing.json", {
        "configuration": selection["key"], "tests": xmake_tests, "host_packages": host,
        "compile_fail": ["xmake", "bazel"], "regression_reproduced": args.prove_regression,
        "clang_tidy": ["xmake", "bazel"] if args.analyze else [],
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--profile-dir", type=Path, required=True)
    parser.add_argument("--conan-home", type=Path)
    parser.add_argument("--bazel-root", type=Path)
    parser.add_argument("--remote", default="conancenter")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--prove-regression", action="store_true")
    parser.add_argument("--analyze", action="store_true", help="Export compile commands and run clang-tidy")
    args = parser.parse_args()
    args.work = args.work.resolve()
    args.profile_dir = args.profile_dir.resolve()
    if args.bazel_root:
        args.bazel_root = args.bazel_root.resolve()
    try:
        verify(args)
    except (SetupError, OSError, ValueError, subprocess.SubprocessError, xml.ParseError) as error:
        print(f"verify_testing: {error}", file=sys.stderr)
        return 1
    print(args.work / "report")


if __name__ == "__main__":
    sys.exit(main())
