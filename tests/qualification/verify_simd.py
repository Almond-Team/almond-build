"""Verify the baseline ISA, aligned and unaligned tails, and runtime SIMD dispatch."""

import argparse
import json
import platform
import re
import subprocess
import sys
from pathlib import Path
from statistics import median

from verify_windows import ROOT, native_commands

from almond_build.integrations.conan_graph import Conan, package_records, packages, profiles, run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment, write_profiles
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


SOURCE = ROOT / "examples/qualification/simd"


def verify(windows, compiler_name, work):
    selected = configuration(windows, compiler_name, 20, "profile", None)
    compiler, linker, env = native_commands(windows, selected)
    objects = []
    for name in ("dispatch_probe", "scalar", "dispatch", "avx2"):
        obj = work / f"{name}.obj"
        flags = ["/arch:AVX2"] if name == "avx2" else []
        run_logged([*compiler, "/EHsc", *flags, f"/Fo{obj}", SOURCE / f"{name}.cpp"],
                   work / f"{name}.log", cwd=work, env=env)
        objects.append(obj)

    llvm = Path(windows["clang_cl"]["path"]).parent
    disassembled = {}
    for name in ("scalar", "dispatch", "avx2"):
        result = run_logged([llvm / "llvm-objdump.exe", "-d", work / f"{name}.obj"],
                            work / f"{name}.asm", cwd=work, env=env)
        disassembled[name] = bool(re.search(r"\b(?:ymm\d+|vpmulld)\b", result.stdout))
    if disassembled != {"scalar": False, "dispatch": False, "avx2": True}:
        raise SetupError(f"Unexpected SIMD instructions in the baseline or advanced object. See {work}.")

    exe = work / "simd-probe.exe"
    run_logged([*linker, f"/OUT:{exe}", f"/PDB:{exe.with_suffix('.pdb')}", *objects, "kernel32.lib"],
               work / "link.log", cwd=work, env=env)
    cases = {}
    for name, options in (("baseline", ["baseline"]), ("auto", ["auto"]), ("avx2", ["avx2"]),
                          ("masked", ["avx2", "mask-avx2"])):
        result = run_logged([exe, *options], work / f"run-{name}.log", cwd=work, env=env)
        match = re.fullmatch(r"kernel=(baseline|avx2) avx2=([01]) cases=(\d+)", result.stdout.strip())
        if not match:
            raise SetupError(f"Missing SIMD test counters. See {work / f'run-{name}.log'}.")
        expected = "avx2" if name in {"auto", "avx2"} and match[2] == "1" else "baseline"
        if match[1] != expected or int(match[3]) != 18:
            raise SetupError(f"Failed runtime SIMD selection for {name}. Expected {expected}.")
        cases[name] = {"selected": match[1], "cpu_avx2": match[2] == "1", "cases": int(match[3])}
    write_json(work / "simd.json", {
        "configuration": selected, "baseline_isa": "x86-64 SSE2", "advanced_isa": "AVX2",
        "binary_sha256": artifact_sha256(exe), "advanced_instructions": disassembled, "dispatch": cases,
    })


def resolve_consumer(source, windows, selected, work, home, ninja, offline):
    if not ninja:
        ninja = (Path(windows["msvc"]["installation"]) / "Common7/IDE/CommonExtensions/Microsoft"
                 / "CMake/Ninja/ninja.exe")
    if not ninja.is_file():
        raise SetupError("Supply the local Ninja executable with --ninja to prepare the Conan package.")
    profile_dir = Path(write_profiles(work / "profiles", selected, windows)["directory"])
    conan = Conan(home)
    extra = json.dumps({"CMAKE_MAKE_PROGRAM": ninja.resolve().as_posix()})
    installed = conan.run(
        "install", source, *profiles(profile_dir), "--lockfile", source / "conan.lock",
        "-of", work / "conan", "--format=json", "--build=missing",
        "-c:h", "tools.cmake.cmaketoolchain:generator=Ninja",
        "-c:h", f"tools.cmake.cmaketoolchain:extra_variables={extra}",
        *(("--no-remote",) if offline else ()), log=work / "conan-install.log",
    )
    graph = json.loads(installed.stdout)
    write_json(work / "conan-graph.json", graph)
    return graph


def verify_providers(windows, compiler_name, work, home, ninja, offline):
    work.mkdir()
    selected = configuration(windows, compiler_name, 20, "profile", None)
    graph = resolve_consumer(SOURCE, windows, selected, work, home, ninja, offline)
    nodes = {node["name"]: node for node in packages(graph) if node["context"] == "host"}
    highway = nodes["highway"]["cpp_info"]["hwy"]
    xsimd = nodes["xsimd"]["cpp_info"]["root"]
    compiler, linker, env = native_commands(windows, selected)
    include_flags = [f"/I{path}" for path in (*highway["includedirs"], *xsimd["includedirs"], SOURCE)]
    defines = [f"/D{value}" for value in highway["defines"]]
    objects = []
    for name in ("libraries_probe", "scalar", "dispatch", "avx2", "highway_kernel", "xsimd_kernel"):
        obj = work / f"{name}.obj"
        flags = ["/arch:AVX2"] if name in {"avx2", "xsimd_kernel"} else []
        run_logged([*compiler, "/EHsc", *include_flags, *defines, *flags, f"/Fo{obj}", SOURCE / f"{name}.cpp"],
                   work / f"{name}.log", cwd=work, env=env)
        objects.append(obj)
    exe = work / "simd-libraries.exe"
    libdirs = [f"/LIBPATH:{path}" for path in highway["libdirs"]]
    libraries = [f"{name}.lib" for name in highway["libs"]]
    run_logged([*linker, f"/OUT:{exe}", f"/PDB:{exe.with_suffix('.pdb')}", *objects,
                *libdirs, *libraries, "kernel32.lib"], work / "link.log", cwd=work, env=env)
    result = run_logged([exe], work / "run.log", cwd=work, env=env)
    header, *rows = result.stdout.splitlines()
    if header != "isa=AVX2 cases=54":
        raise SetupError("The provider comparison did not validate all three kernels on AVX2.")
    grouped = {}
    for row in rows:
        name, offset, count, sample, elapsed = row.split(",")
        key = name, int(offset), int(count)
        grouped.setdefault(key, {})[int(sample)] = float(elapsed)
    expected = {(name, offset, count) for name in ("highway", "xsimd", "intrinsics")
                for offset in (0, 1) for count in (1027, 262143)}
    if grouped.keys() != expected or any(sorted(samples) != list(range(7)) for samples in grouped.values()):
        raise SetupError("The SIMD comparison is missing timing samples.")
    write_json(work / "providers.json", {
        "configuration": selected, "machine": platform.platform(), "isa": "AVX2",
        "correctness_cases": 54, "tolerance": "exact uint32 modulo 2^32",
        "packages": package_records(graph), "lock_sha256": artifact_sha256(SOURCE / "conan.lock"),
        "timings": [{"provider": name, "offset_elements": offset, "length": count,
                     "median_ns_per_element": median(samples.values()), "samples_ns_per_element": list(samples.values())}
                    for (name, offset, count), samples in sorted(grouped.items())],
    })


def verify_hotspots(windows, compiler_name, work, home, ninja, offline):
    source = SOURCE.parent / "numerical-hotspots"
    work.mkdir()
    selected = configuration(windows, compiler_name, 20, "profile", None)
    graph = resolve_consumer(source, windows, selected, work, home, ninja, offline)
    info = next(node["cpp_info"]["sleef"] for node in packages(graph) if node["name"] == "sleef")
    compiler, linker, env = native_commands(windows, selected)
    include_flags = [f"/I{path}" for path in info["includedirs"]]
    defines = [f"/D{value}" for value in info["defines"]]
    objects = []
    for path in (source / "hotspots.cpp", source / "sleef_kernel.cpp", SOURCE / "dispatch.cpp",
                 SOURCE / "avx2.cpp", SOURCE / "scalar.cpp"):
        obj = work / f"{path.stem}.obj"
        flags = ["/arch:AVX2"] if path.stem in {"sleef_kernel", "avx2"} else []
        run_logged([*compiler, "/EHsc", *include_flags, *defines, *flags, f"/Fo{obj}", path],
                   work / f"{path.stem}.log", cwd=work, env=env)
        objects.append(obj)
    exe = work / "hotspots.exe"
    libdirs = [f"/LIBPATH:{path}" for path in info["libdirs"]]
    libraries = [f"{name}.lib" for name in info["libs"]]
    run_logged([*linker, f"/OUT:{exe}", f"/PDB:{exe.with_suffix('.pdb')}", *objects,
                *libdirs, *libraries, "kernel32.lib"], work / "link.log", cwd=work, env=env)
    result = run_logged([exe], work / "run.log", cwd=work, env=env)
    columns = {"gemm": ("prepare_ms", "multiply_ms", "reduce_ms", "checksum"),
               "trig": ("prepare_ms", "scalar_sincos_ms", "sleef_sincos_ms", "reduce_ms", "checksum")}
    timings = {"gemm": [], "trig": []}
    error = None
    for line in result.stdout.splitlines():
        if line.startswith("max_abs_trig_error="):
            error = float(line.split("=", 1)[1])
        else:
            label, sample, *raw = line.split(",")
            timings[label].append({"sample": int(sample), **dict(zip(columns[label], map(float, raw), strict=True))})
    if error is None or any([row["sample"] for row in samples] != list(range(7)) for samples in timings.values()):
        raise SetupError("Missing correctness or timing results for the numerical hotspots.")
    write_json(work / "hotspots.json", {
        "configuration": selected, "machine": platform.platform(),
        "packages": package_records(graph), "lock_sha256": artifact_sha256(source / "conan.lock"),
        "workloads": {
            "gemm": {"shape": [4, 4, 4], "batch": 16384, "layout": "column-major",
                     "leading_dimensions": [4, 4, 4], "dtype": "FP64", "max_allowed_absolute_error": 1e-12},
            "trig": {"operation": "sincos", "angles": 262147, "range": "[-4*pi, 4*pi]", "dtype": "FP64",
                     "max_allowed_absolute_error": 2e-15, "observed_max_absolute_error": error},
        },
        "samples": timings,
        "median_ms": {label: {name: median(row[name] for row in samples) for name in columns[label][:-1]}
                      for label, samples in timings.items()},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--compiler", choices=("msvc", "clang-cl"), default="msvc")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--providers", action="store_true", help="Also compare Conan Highway and xsimd")
    parser.add_argument("--hotspots", action="store_true", help="Measure the small GEMM and SLEEF workloads")
    parser.add_argument("--conan-home", type=Path, help="Reuse a project Conan home for the provider comparison")
    parser.add_argument("--ninja", type=Path, help="Use this installed Ninja for the Highway recipe")
    parser.add_argument("--offline", action="store_true", help="Resolve provider packages only from the Conan cache")
    args = parser.parse_args()
    try:
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        work = args.work.resolve()
        work.mkdir(parents=True, exist_ok=False)
        verify(windows, args.compiler, work)
        if args.providers:
            verify_providers(windows, args.compiler, work / "providers", args.conan_home or work / "c",
                             args.ninja, args.offline)
        if args.hotspots:
            verify_hotspots(windows, args.compiler, work / "hotspots", args.conan_home or work / "c",
                            args.ninja, args.offline)
    except (OSError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-simd: {error}", file=sys.stderr)
        return 1
    print(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
