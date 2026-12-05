"""Qualify each optional numerical or execution dependency in its own host graph."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from statistics import median

from numerical_fixture import graph_flags, native_program
from verify_blas import build_arguments, imported_dlls
from verify_windows import ROOT

from almond_build.integrations.conan_graph import Conan, package_records, run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


SOURCE = ROOT / "examples/qualification/numerical-addons"
CASES = {
    "glm": ("glm",), "boost": ("boost_math", "boost_mp"), "xtensor": ("xtensor",), "nlopt": ("nlopt",),
    "sundials": ("sundials",), "onetbb": ("onetbb",), "taskflow": ("taskflow",),
    "mimalloc": ("allocator",), "jemalloc": ("allocator",), "none": ("allocator",),
}


def prepare(conan, arguments, case, work, create_lock, allow_build):
    work.mkdir()
    options = [*arguments, "-o:h", f"&:probe={case}"]
    lock = SOURCE / "locks" / f"{case}.lock"
    if create_lock:
        lock = work / "conan.lock"
        conan.run("lock", "create", SOURCE, *options, "--lockfile=", "--lockfile-out", lock,
                  log=work / "lock.log")
    installed = conan.run("install", SOURCE, *options, "--lockfile", lock, "-of", work / "metadata",
                          "--build=missing" if allow_build else "--build=never", "--format=json",
                          log=work / "conan.log")
    graph = json.loads(installed.stdout)
    write_json(work / "graph.json", graph)
    host = [row for row in package_records(graph) if row["context"] == "host"]
    if case == "none" and host or case != "none" and not any(
            row["reference"].split("/")[0] == case and row["full_reference"] for row in host):
        raise SetupError(f"Unexpected Conan host graph for {case}.")
    return graph, {"packages": host, "lock_sha256": artifact_sha256(lock)}


def compile_case(windows, selected, graph, case, work):
    cc, link, runtime = graph_flags(graph)
    if case in {"mimalloc", "jemalloc"}:
        cc.append(f"/DALMOND_{case.upper()}")
    if case == "mimalloc":
        link.append("advapi32.lib")
    programs = {}
    for name in CASES[case]:
        directory = work / name
        exe, env = native_program(windows, selected, [SOURCE / f"{name}.cpp"], directory,
                                  cc_flags=cc, link_flags=link, runtime=runtime)
        if name == "allocator":
            env = {key: value for key, value in env.items()
                   if not key.upper().startswith(("MIMALLOC_", "MALLOC_CONF"))}
        programs[name] = (exe, env, directory)
    return programs


def run_case(programs):
    return {
        name: run_logged([exe], directory / "run.log", cwd=directory, env=env).stdout.strip()
        for name, (exe, env, directory) in programs.items()
    }


def allocator_comparison(programs):
    order = list(programs)
    times = {key: [] for key in order}
    for i in range(7):
        for name in order[i % len(order):] + order[:i % len(order)]:
            exe, env, directory = programs[name]["allocator"]
            result = run_logged([exe], directory / f"sample-{i}.log", cwd=directory, env=env)
            samples = {key: float(duration) for key, duration in
                       (pair.split("=") for pair in result.stdout.split())}
            if samples.keys() != {"allocate_ms", "use_ms", "release_ms"}:
                raise SetupError(f"Unexpected allocator report for {name}.")
            times[name].append(samples)
    return {name: {"samples": samples, "median": {key: median(row[key] for row in samples) for key in samples[0]}}
            for name, samples in times.items()}


def openmp_and_pmr(windows, selected, work):
    outcomes = {}
    llvm = Path(windows["clang_cl"]["path"]).parent
    for name, sources, flags in (
        ("openmp", ["openmp.cpp"], ["/openmp"]),
        ("pmr", ["pmr.cpp", "pmr_provider.cpp"], []),
    ):
        directory = work / name
        exe, env = native_program(windows, selected, [SOURCE / file for file in sources], directory,
                                  cc_flags=flags)
        env = {key: value for key, value in env.items() if not key.upper().startswith("OMP_")}
        result = run_logged([exe], directory / "run.log", cwd=directory, env=env).stdout.strip()
        imports = sorted(imported_dlls(llvm, exe, directory / "imports.log"))
        if name == "openmp" and not any("vcomp" in dll.lower() for dll in imports):
            raise SetupError("OpenMP is missing the MSVC runtime import.")
        outcomes[name] = {"output": result, "imports": imports}
    return outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--conan-home", type=Path)
    parser.add_argument("--ninja", type=Path)
    parser.add_argument("--probe", choices=(*CASES, "platform", "allocators"), action="append", required=True)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--create-lock", action="store_true")
    args = parser.parse_args()
    try:
        work = args.work.resolve()
        work.mkdir(parents=True, exist_ok=False)
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        selected = configuration(windows, "msvc", 20, "release", None)
        conan = Conan(args.conan_home or work / "c")
        _, arguments = build_arguments(windows, selected, work, args.ninja)
        arguments.append("--no-remote" if args.offline else "-r=conancenter")
        all_cases = ["none", "mimalloc", "jemalloc"] if "allocators" in args.probe else []
        all_cases.extend(name for name in args.probe if name in CASES)
        outcomes = {}
        allocator_programs = {}
        if "platform" in args.probe:
            outcomes.update(openmp_and_pmr(windows, selected, work))
        for case in dict.fromkeys(all_cases):
            graph, record = prepare(conan, arguments, case, work / case, args.create_lock, args.prepare)
            programs = compile_case(windows, selected, graph, case, work / case)
            outcomes[case] = {**record, "runs": run_case(programs)}
            if case in {"none", "mimalloc", "jemalloc"}:
                allocator_programs[case] = programs
        if "allocators" in args.probe:
            outcomes["allocator_comparison"] = allocator_comparison(allocator_programs)
        write_json(work / "addons.json", {"configuration": selected, "results": outcomes})
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-numerical-addons: {error}", file=sys.stderr)
        return 1
    print(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
