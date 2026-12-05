"""Verify the locked Conan CLBlast package with an Intel OpenCL GPU."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from numerical_fixture import graph_flags, native_program
from verify_blas import build_arguments, imported_dlls
from verify_vulkan import values
from verify_windows import ROOT

from almond_build.integrations.conan_graph import Conan, graph_error, package_records, run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


SOURCE = ROOT / "examples/qualification/opencl"


def verify(args, windows):
    selected = configuration(windows, "msvc", 20, "release", None)
    conan = Conan(args.conan_home or args.work / "c")
    _, options = build_arguments(windows, selected, args.work, args.ninja)
    options.append("--no-remote" if args.offline else "--remote=conancenter")
    lock = SOURCE / "conan.lock"
    if args.create_lock:
        lock = args.work / "conan.lock"
        conan.run("lock", "create", SOURCE, *options, "--lockfile=", "--lockfile-out", lock,
                  log=args.work / "make-lock.log")
    options += ["--lockfile", lock, "--format=json"]
    availability = conan.run("graph", "info", SOURCE, *options, "--build=never",
                             log=args.work / "availability.log", check=False)
    write_json(args.work / "availability.json", json.loads(availability.stdout))
    installed = conan.run("install", SOURCE, *options, "--build=missing" if args.prepare else "--build=never",
                          "--output-folder", args.work, log=args.work / "install.log",
                          timeout=3600 if args.prepare else 900)
    graph = json.loads(installed.stdout)
    write_json(args.work / "graph.json", graph)
    packages = [row for row in package_records(graph) if row["context"] == "host"]
    if graph_error(graph) or not any(row["reference"] == "clblast/1.7.0" for row in packages) or not all(
            row["full_reference"] for row in packages):
        raise SetupError("Expected the complete CLBlast/OpenCL host graph.")
    compile_flags, link_flags, runtime = graph_flags(graph)
    binary, env = native_program(
        windows, selected, [SOURCE / "clblast_probe.cpp"], args.work / "native",
        cc_flags=compile_flags, link_flags=[*link_flags, "advapi32.lib", "ole32.lib"], runtime=runtime,
    )
    run = run_logged([binary], args.work / "run.log", cwd=binary.parent, env=env, timeout=180)
    observed = values(run.stdout)
    if (observed.get("result") != "pass" or "Intel" not in observed.get("device", "")
            or observed.get("operation") != "sgemm-row-major" or int(observed.get("clblast_event_ns", 0)) <= 0):
        raise SetupError("The Intel OpenCL GPU did not report a qualified CLBlast result.")
    llvm = Path(windows["clang_cl"]["path"]).parent
    imports = sorted(imported_dlls(llvm, binary, args.work / "imports.log"))
    write_json(args.work / "clblast.json", {
        "configuration": selected, "os": list(sys.getwindowsversion()[:3]),
        "lock_sha256": artifact_sha256(lock), "packages": packages,
        "compiled": True, "native_execution": "passed", "result": observed, "imports": imports,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--conan-home", type=Path)
    parser.add_argument("--ninja", type=Path)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--create-lock", action="store_true")
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        verify(args, windows)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-clblast: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
