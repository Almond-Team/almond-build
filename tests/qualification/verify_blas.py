"""Verify the standalone Conan CPU backend with Xmake and Bazel."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from verify_windows import ROOT

from almond_build.integrations.conan_graph import Conan, graph_error, package_records, profiles, run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment, write_profiles
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments
from almond_build.integrations.xmake_config import xmake_environment


SOURCE = ROOT / "examples/qualification/blas"
OPENBLAS = "openblas/0.3.30"
OPTIONS = {
    "shared": "True", "build_lapack": "True", "dynamic_arch": "True", "use_thread": "True", "use_locking": "True",
}


def build_arguments(windows, selected, work, ninja=None):
    profile = Path(write_profiles(work / "profiles", selected, windows)["directory"])
    if ninja is None:
        ninja = (Path(windows["msvc"]["installation"]) / "Common7/IDE/CommonExtensions/Microsoft"
                 / "CMake/Ninja/ninja.exe")
    if not ninja.is_file():
        raise SetupError(f"Local Ninja was not found: {ninja}. Supply --ninja.")
    extra = json.dumps({"CMAKE_MAKE_PROGRAM": ninja.resolve().as_posix()})
    return profile, [
        *profiles(profile), "-c:h", "tools.cmake.cmaketoolchain:generator=Ninja",
        "-c:h", f"tools.cmake.cmaketoolchain:extra_variables={extra}", "-c:a", "tools.build:jobs=4",
    ]


def availability(args, windows):
    conan = Conan(args.conan_home or args.work / "c")
    outcomes = []
    for compiler in ("msvc", "clang-cl"):
        selected = configuration(windows, compiler, 20, "release", None)
        _, arguments = build_arguments(windows, selected, args.work, args.ninja)
        arguments += [value for key, option in OPTIONS.items() for value in ("-o:h", f"openblas/*:{key}={option}")]
        result = conan.run("graph", "info", f"--requires={OPENBLAS}", *arguments, "--build=never",
                           "--format=json", "--no-remote" if args.offline else "-r=conancenter",
                           log=args.work / f"{compiler}.log", check=False)
        graph = json.loads(result.stdout)
        write_json(args.work / f"{compiler}.json", graph)
        match = [row for row in package_records(graph) if row["reference"] == OPENBLAS]
        if len(match) != 1 or not match[0]["package_id"] or not match[0]["recipe_revision"]:
            raise SetupError(f"Conan did not resolve the OpenBLAS recipe or exact package ID for {compiler}.")
        outcomes.append({"configuration": selected, **match[0]})
    write_json(args.work / "availability.json", {"variants": outcomes})


def provider_arguments(windows, compiler, ninja):
    clang_cl = Path(windows["clang_cl"]["path"])
    asm = clang_cl if compiler == "clang-cl" else clang_cl.with_name("clang.exe")
    link = asm.with_name("lld-link.exe")
    conventions = SOURCE / "openblas-windows.cmake"
    if not ninja:
        ninja = (Path(windows["msvc"]["installation"]) / "Common7/IDE/CommonExtensions/Microsoft"
                 / "CMake/Ninja/ninja.exe")
    extra = {
        "CMAKE_MAKE_PROGRAM": ninja.resolve().as_posix(), "CMAKE_ASM_COMPILER": asm.as_posix(),
        "CMAKE_LINKER": link.as_posix(),
        "CMAKE_PROJECT_OpenBLAS_INCLUDE": conventions.as_posix(),
        "CMAKE_ASM_COMPILE_OPTIONS_MSVC_RUNTIME_LIBRARY_MultiThreadedDLL": "",
    }
    variant = "windows"
    if compiler == "clang-cl":
        extra["DYNAMIC_LIST"] = "CORE2;HASWELL"
        variant += "-dynamic-core2-haswell"
    arguments = [
        "-c:h", f"openblas/*:tools.cmake.cmaketoolchain:extra_variables={json.dumps(extra)}",
        "-c:h", (f"openblas/*:user.almond:openblas_fixture={variant}-"
                 f"{artifact_sha256(asm)}-{artifact_sha256(link)}-{artifact_sha256(conventions)}"),
        "-c:h", 'openblas/*:tools.info.package_id:confs+=["user.almond:openblas_fixture"]',
    ]
    if compiler == "msvc":
        arguments += ["-o:h", "openblas/*:dynamic_arch=False", "-o:h", "openblas/*:target=CORE2"]
    return arguments


def selection(backend, bridge=None):
    return ["-o:h", f"&:cpu_backend={backend}", "-o:h", f"almond-qualification-blas/*:backend={bridge or backend}"]


def verify_conflict(conan, workspace, arguments, work, backend, bridge, expected, label):
    result = conan.run("install", workspace, *arguments, *selection(backend, bridge),
                       "--build=missing:almond-qualification-blas/*",
                       "--lockfile=", "--format=json", "-of", work / label, log=work / f"{label}.log", check=False)
    if not result.returncode or any(text not in result.stderr for text in expected):
        raise SetupError(f"Conan did not give the expected {label} diagnostic. See {work / f'{label}.log'}.")
    return {"options": selection(backend, bridge), "diagnostic": next(
        line.strip() for line in result.stderr.splitlines() if expected[0] in line
    )}


def run_probe(exe, arguments, env, log, *, core=None):
    if core:
        env = {**env, "OPENBLAS_CORETYPE": core}
    result = run_logged([exe, *arguments], log, cwd=exe.parent, env=env)
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines())
    if fields.get("index_bits") != "32" or "operations" not in fields:
        raise SetupError(f"The BLAS ABI or operations are missing in {log}.")
    return fields


def imported_dlls(llvm, image, log):
    result = run_logged([llvm / "llvm-readobj.exe", "--coff-imports", image], log)
    return set(re.findall(r"^\s*Name:\s*(\S+\.dll)\s*$", result.stdout, re.M | re.I))


def audit_runtime(llvm, image, system, report):
    pending = [image]
    local = set()
    platform = set()
    while pending:
        binary = pending.pop()
        if binary.name.lower() in local:
            continue
        local.add(binary.name.lower())
        for dll in imported_dlls(llvm, binary, report / f"{binary.name}.imports.log"):
            path = image.parent / dll
            if path.is_file():
                pending.append(path)
            elif (system / dll).is_file() or dll.lower().startswith(("api-ms-win-", "ext-ms-win-")):
                platform.add(dll)
            else:
                raise SetupError(f"Missing runtime {dll}, imported by {binary.name}.")
    return {"local": sorted(local), "system": sorted(platform)}


def stage_runtime(windows, exe, provider_dlls, work):
    llvm = Path(windows["clang_cl"]["path"]).parent
    system = Path(os.environ["SystemRoot"]) / "System32"
    work.mkdir()
    stage = work / "dist"
    stage.mkdir()
    image = stage / exe.name
    shutil.copyfile(exe, image)
    negative = None
    if provider_dlls:
        try:
            audit_runtime(llvm, image, system, work / "negative")
        except SetupError as error:
            if not re.search(r"Missing runtime .*openblas.*\.dll", str(error), re.I):
                raise
            negative = str(error)
        else:
            raise SetupError("Runtime verification unexpectedly passed without the provider DLL.")
        for binary in provider_dlls:
            shutil.copyfile(binary, stage / binary.name)
    closure = audit_runtime(llvm, image, system, work / "runtime")
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("OPENBLAS_", "OMP_", "MKL_"))}
    env["PATH"] = str(system)
    captured = run_probe(image, [], env, work / "clean-process.log")
    return {"runtime": closure, "missing_runtime": negative, "run": captured,
            "files": {path.name: artifact_sha256(path) for path in stage.iterdir()}}


def bazel_build(args, conan, workspace, profile, metadata):
    prefix = [sys.executable, "-B", ROOT / "scripts/bazel.py", "--workspace", workspace,
              "--configuration", profile / "selection.json", "--conan-dir", metadata,
              "--output-user-root", args.bazel_root or args.work / "bo",
              *(["--offline"] if args.offline else []), "--"]
    flags = ["--lockfile_mode=off", "//:blas_probe"]
    try:
        run_logged([*prefix, "build", *flags], args.work / "bazel-build.log", env=conan.env)
        locations = run_logged([*prefix, "cquery", *flags, "--output=files"], args.work / "bazel-cquery.log",
                               env=conan.env).stdout.splitlines()
        root = run_logged([*prefix, "info", "execution_root"], args.work / "bazel-root.log",
                          env=conan.env).stdout.strip()
        path, = [Path(root) / item for item in locations if item.endswith("/blas_probe.exe")]
        return path
    finally:
        run_logged([*prefix, "shutdown"], args.work / "bazel-shutdown.log", env=conan.env, check=False)


def verify(args, windows):
    workspace = args.work / "s"
    shutil.copytree(SOURCE, workspace)
    for patch in (SOURCE.parent / "builtin-bazel").glob("rules_cc-*.patch"):
        shutil.copyfile(patch, workspace / patch.name)
    conan = Conan(args.conan_home or args.work / "c", xmake_root=args.work / "xg")
    profile, arguments = build_arguments(
        windows, configuration(windows, args.compiler, 20, "release", None), args.work, args.ninja,
    )
    arguments.append("--no-remote" if args.offline else "-r=conancenter")
    if args.backend == "openblas":
        arguments.extend(provider_arguments(windows, args.compiler, args.ninja))
    conan.run("export", ROOT / "conan/almond-build", "--no-remote", log=args.work / "integration.log")
    conan.run("export", workspace / "bridge", "--no-remote", log=args.work / "bridge.log")
    rejects = {"index_abi": verify_conflict(
        conan, workspace, arguments, args.work, "fixture-ilp64", "fixture-ilp64",
        ("BLAS index ABI mismatch", "LP64", "ILP64"), "index-abi",
    )}
    lock = SOURCE / "locks" / f"{args.backend}.lock"
    build_options = [*arguments, *selection(args.backend)]
    if args.create_lock:
        lock = args.work / f"{args.backend}.lock"
        conan.run("lock", "create", workspace, *build_options, "--lockfile=", "--lockfile-out", lock,
                  log=args.work / "make-lock.log")
    build_options += ["--lockfile", lock]
    conan.run("build", workspace, *build_options, "--build=missing" if args.prepare else "--build=missing:almond-qualification-blas/*",
              "-of", workspace, log=args.work / "conan-build.log", timeout=3600 if args.prepare else 900)
    graph = conan.graph(workspace, build_options, args.work / "conan-graph.json")
    expected = {"almond-qualification-blas/0.1.0"}
    if args.backend == "openblas":
        expected.update({OPENBLAS, "eigen/5.0.1"})
    host = [row for row in package_records(graph) if row["context"] == "host"]
    if graph_error(graph) or {row["reference"] for row in host} != expected or not all(
            row["full_reference"] for row in host):
        raise SetupError(f"Unexpected Conan host graph. See {args.work / 'conan-graph.json'}.")

    metadata = workspace / "build/conan"
    prepared, env = xmake_environment(metadata)
    xmake_exe = Path(prepared["builddir"]) / "blas_probe.exe"
    provider_dlls = []
    if args.backend == "openblas":
        provider = next(row for row in host if row["reference"] == OPENBLAS)
        cached = conan.run("cache", "path", provider["full_reference"], log=args.work / "provider-cache.log")
        provider_dlls = sorted((Path(cached.stdout.strip()) / "bin").glob("*.dll"))
        if not provider_dlls:
            raise SetupError(f"No provider DLLs in the package {provider['full_reference']}.")
    executions = {"xmake": stage_runtime(windows, xmake_exe, provider_dlls, args.work / "xmake")}
    if not args.xmake_only:
        other = bazel_build(args, conan, workspace, profile, metadata)
        executions["bazel"] = stage_runtime(windows, other, provider_dlls, args.work / "bazel")
        left, right = (execution["run"] for execution in executions.values())
        if {k: v for k, v in left.items() if not k.endswith("_ms")} != {
                k: v for k, v in right.items() if not k.endswith("_ms")}:
            raise SetupError("Xmake and Bazel produced different provider interfaces or results.")
    threading = None
    if args.backend == "openblas":
        rejects["two_providers"] = verify_conflict(
            conan, workspace, arguments, args.work, "onemkl", "openblas",
            ("CPU backend conflict", "consumer cpu_backend=onemkl", "backend=openblas"), "two-providers",
        )
        clean = {k: v for k, v in env.items() if not k.upper().startswith(("OPENBLAS_", "OMP_", "MKL_"))}
        image = args.work / "xmake/dist" / xmake_exe.name
        selector = None if args.compiler == "msvc" else "PRESCOTT"
        # With DYNAMIC_LIST, OpenBLAS 0.3.30 reports its Prescott kernel under the Katmai alias.
        baseline = "GENERIC" if selector is None else "KATMAI"
        threading = {
            "serial": run_probe(image, [1], clean, args.work / "threads-1.log"),
            "parallel": run_probe(image, [2], clean, args.work / "threads-2.log"),
            "baseline_isa": run_probe(image, [1], clean, args.work / "baseline-isa.log", core=selector),
        }
        if args.compiler == "clang-cl":
            dispatch = run_probe(image, [1], clean, args.work / "dispatch-isa.log", core="CORE2")
            if dispatch["core"].upper() != "CORE2":
                raise SetupError("The dynamic provider did not switch to CORE2.")
            threading["dispatch_isa"] = dispatch
        if threading["baseline_isa"]["core"].upper() != baseline or threading["serial"]["threads"] != "1" or (
                threading["parallel"]["threads"] != "2"):
            raise SetupError("The provider did not select the declared baseline ISA or thread counts.")
    write_json(args.work / "blas.json", {
        "backend": args.backend, "lock_sha256": artifact_sha256(lock), "packages": host,
        "executions": executions, "rejections": rejects, "threading": threading,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--ninja", type=Path)
    parser.add_argument("--conan-home", type=Path)
    parser.add_argument("--bazel-root", type=Path)
    parser.add_argument("--backend", choices=("none", "openblas"), default="none")
    parser.add_argument("--compiler", choices=("msvc", "clang-cl"), default="msvc")
    parser.add_argument("--prepare", action="store_true", help="Resolve or build third-party binaries explicitly")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--create-lock", action="store_true", help="Create a new lock in the run directory")
    parser.add_argument("--xmake-only", action="store_true", help="Skip the Bazel replay")
    parser.add_argument("--availability", action="store_true", help="Check both exact Conan binary configurations")
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        if args.availability:
            availability(args, windows)
        else:
            verify(args, windows)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-blas: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
