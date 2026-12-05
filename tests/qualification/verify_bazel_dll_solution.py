"""Verify an exported Bazel solution with the locked OpenBLAS DLL on Windows."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

from verify_blas import OPENBLAS, SOURCE, build_arguments, provider_arguments, selection
from verify_vulkan import values
from verify_windows import ROOT, verify_pdb

from almond_build.integrations.conan_graph import Conan, package_records, run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


TARGET = "//:dll_solution_probe"
NS = {"msbuild": "http://schemas.microsoft.com/developer/msbuild/2003"}


def build_workspace(args, windows):
    workspace = args.work / "s"
    shutil.copytree(SOURCE, workspace)
    for patch in (SOURCE.parent / "builtin-bazel").glob("rules_cc-*.patch"):
        shutil.copyfile(patch, workspace / patch.name)
    selected = configuration(windows, "msvc", 20, "release", None)
    profile, options = build_arguments(windows, selected, args.work, args.ninja)
    conan = Conan(args.conan_home, xmake_root=args.work / "xg")
    conan.run("export", ROOT / "conan/almond-build", "--no-remote", log=args.work / "integration.log")
    conan.run("export", workspace / "bridge", "--no-remote", log=args.work / "bridge.log")
    options += [*provider_arguments(windows, "msvc", args.ninja), *selection("openblas"),
                "--no-remote", "--lockfile", SOURCE / "locks/openblas.lock"]
    conan.run("install", workspace, *options, "--build=missing:almond-qualification-blas/*",
              "-of", workspace, log=args.work / "conan.log")
    graph = conan.graph(workspace, options, args.work / "graph.json")
    provider, = [row for row in package_records(graph) if row["reference"] == OPENBLAS]
    if not provider["full_reference"]:
        raise SetupError("OpenBLAS did not resolve to a locked binary.")
    package = conan.run("cache", "path", provider["full_reference"], log=args.work / "package-path.log")
    dll = Path(package.stdout.strip()) / "bin/openblas.dll"
    if not dll.is_file():
        raise SetupError(f"The selected Conan package does not contain {dll}.")
    return workspace, profile, selected, provider["full_reference"], dll


def checked_output(path, dll):
    data = values(path.read_text(encoding="utf-8"))
    if data.get("gemm") != "19,22,43,50" or not data.get("openblas"):
        raise SetupError(f"The launch did not complete the known GEMM: {path}.")
    loaded = Path(data["openblas"])
    if not loaded.is_file() or artifact_sha256(loaded) != artifact_sha256(dll):
        raise SetupError(f"The launch loaded an unexpected OpenBLAS DLL: {loaded}.")
    return data


def verify(args, windows):
    workspace, profile, selected, provider, dll = build_workspace(args, windows)
    configuration_path = profile / "selection.json"
    conan_dir = workspace / "build/conan"
    options = ["--workspace", workspace, "--conan-dir", conan_dir, "--configuration", configuration_path,
               "--output-user-root", args.bazel_root]
    solution = Path(run_logged(
        [sys.executable, "-B", ROOT / "scripts/solutions.py", "bazel", *options,
         "--output", args.work / "sln", "--target", TARGET], args.work / "solution.log", timeout=180,
    ).stdout.strip())
    project = solution.with_name("dll_solution_probe.vcxproj")
    tree = ElementTree.parse(project)
    exe = Path(tree.findtext(".//msbuild:LocalDebuggerCommand", namespaces=NS))
    command_env = tree.findtext(".//msbuild:LocalDebuggerEnvironment", default="", namespaces=NS)

    cli = [sys.executable, "-B", ROOT / "scripts/bazel.py", "--offline", *options, "--"]
    run_logged([*cli, "build", "--lockfile_mode=off", TARGET], args.work / "cli-build.log", timeout=300)
    debugger_dlls = [Path(path) / dll.name for path in command_env.removeprefix("PATH=").split(";")
                     if path and not path.startswith("$")]
    expected_hash = artifact_sha256(dll)
    if not any(candidate.is_file() and artifact_sha256(candidate) == expected_hash for candidate in debugger_dlls):
        raise SetupError("The generated solution debugger PATH omitted the selected Conan DLL.")
    cli_report = args.work / "cli-run.log"
    cli_env = {**os.environ, "PATH": os.pathsep.join([str(dll.parent), os.environ["PATH"]]),
               "ALMOND_QUAL_IDE_REPORT": str(cli_report)}
    run_logged([exe], args.work / "cli.stdout.log", cwd=workspace, env=cli_env, timeout=30)
    direct = checked_output(cli_report, dll)

    vs = Path(windows["msvc"]["installation"])
    msbuild = vs / "MSBuild/Current/Bin/amd64/MSBuild.exe"
    run_logged([msbuild, solution, "-nologo", "-m:1", f"-p:Configuration={selected['key']}", "-p:Platform=x64"],
               args.work / "solution-build.log", timeout=300)
    pdbs = sorted(exe.parent.glob(f"{exe.stem}*.pdb"))
    if len(pdbs) != 1:
        raise SetupError(f"Expected one PDB beside {exe}, got {pdbs}.")
    symbols = verify_pdb(exe, pdbs[0], Path(windows["clang_cl"]["path"]).parent, args.work, os.environ)

    devenv = vs / "Common7/IDE/devenv.com"
    if not devenv.is_file():
        raise SetupError(f"IDE launch from the solution requires {devenv}.")
    ide_report = args.work / "ide-run.log"
    ide_env = {**os.environ, "ALMOND_QUAL_IDE_REPORT": str(ide_report)}
    run_logged([devenv, solution, "/RunExit", "/Out", args.work / "ide-output.log"],
               args.work / "ide-launch.log", env=ide_env, cwd=workspace, timeout=150)
    opened = checked_output(ide_report, dll)
    if opened["gemm"] != direct["gemm"]:
        raise SetupError("The IDE result differs from the Bazel CLI.")
    write_json(args.work / "solution.json", {
        "solution": str(solution), "binary": str(exe), "pdb": symbols, "openblas": provider,
        "dll_sha256": expected_hash, "cli": direct, "visual_studio": opened,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--conan-home", type=Path, required=True)
    parser.add_argument("--bazel-root", type=Path, required=True)
    parser.add_argument("--ninja", type=Path)
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.bazel_root = args.bazel_root.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        verify(args, windows)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError, ElementTree.ParseError) as error:
        print(f"verify-bazel-dll-solution: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
