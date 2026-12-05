"""Probe optional LLVM tools, Windows sanitizer availability and the candidate standard SIMD API."""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

from verify_compiler_tools import FIXTURE
from verify_windows import ROOT, native_commands

from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


SOURCE = ROOT / "examples/qualification/simd"


def verify_ir(sdk, work):
    bin_dir = sdk / "bin"
    source = FIXTURE / "ir_kernel.cpp"
    original, optimized, obj = (work / name for name in ("kernel.ll", "kernel-opt.ll", "kernel.obj"))
    version = run_logged([bin_dir / "opt.exe", "--version"], work / "llvm-version.log").stdout.strip()
    run_logged([
        bin_dir / "clang.exe", "--target=x86_64-pc-windows-msvc", "-std=c++20",
        "-O0", "-Xclang", "-disable-O0-optnone", "-S", "-emit-llvm", source, "-o", original,
    ], work / "clang-ir.log")
    passes = "mem2reg,instcombine,simplifycfg"
    run_logged([bin_dir / "opt.exe", f"-passes={passes}", "-S", original, "-o", optimized],
               work / "opt.log")
    ir = optimized.read_text(encoding="utf-8")
    if "alloca" not in original.read_text(encoding="utf-8") or "alloca" in ir or "shl i32" not in ir:
        raise SetupError("Expected opt to remove local storage and lower the multiply by two.")
    run_logged([bin_dir / "llc.exe", "-filetype=obj", optimized, "-o", obj], work / "llc.log")
    header = run_logged([bin_dir / "llvm-readobj.exe", "--file-headers", obj], work / "coff-header.log").stdout
    symbol = run_logged([bin_dir / "llvm-nm.exe", "--defined-only", obj], work / "symbols.log").stdout
    if "IMAGE_FILE_MACHINE_AMD64" not in header or not re.search(r"\bT almond_codegen$", symbol, re.MULTILINE):
        raise SetupError("llc did not emit the expected native COFF symbol.")

    match = 'match functionDecl(isDefinition(), hasName("almond_codegen")).bind("kernel")'
    ast = run_logged([bin_dir / "clang-query.exe", "-c", match, source, "--", "-std=c++20"], work / "ast.log")
    header = sdk / "include/clang/Tooling/Tooling.h"
    config = sdk / "lib/cmake/clang/ClangConfig.cmake"
    if not all(path.is_file() for path in (header, config)) or "1 match." not in ast.stdout:
        raise SetupError("The chosen Clang SDK did not provide the LibTooling AST match and development metadata.")
    write_json(work / "ir-tools.json", {
        "sdk": str(sdk), "llvm_version": version, "opt": {"passes": passes, "removed_alloca": True},
        "llc": {"machine": "AMD64", "symbol": "almond_codegen", "sha256": artifact_sha256(obj)},
        "libtooling": {"driver": "clang-query", "matches": 1, "header": str(header), "cmake_config": str(config)},
        "mlir": {"status": "deferred", "requires": "version-matched LLVM/MLIR SDK and lowering workload",
                 "mlir_opt_in_selected_sdk": (bin_dir / "mlir-opt.exe").is_file(),
                 "cmake_config_in_selected_sdk": (sdk / "lib/cmake/mlir/MLIRConfig.cmake").is_file()},
    })


def verify_std_simd(windows, gcc, work):
    version = run_logged([gcc, "--version"], work / "gcc-version.log", timeout=30).stdout.splitlines()[0]
    env = os.environ | {"PATH": os.pathsep.join((str(gcc.parent), os.environ.get("PATH", "")))}
    flags = ["-std=c++26", "-march=x86-64", "-mno-avx", "-mno-avx2", "-O2",
             "-fno-tree-loop-vectorize", "-fno-tree-slp-vectorize", "-Wall", "-Wextra", "-Werror"]
    obj, exe = work / "std_simd_probe.obj", work / "std_simd_probe.exe"
    source = SOURCE / "std_simd_probe.cpp"
    run_logged([gcc, *flags, "-c", source, "-o", obj], work / "compile.log", cwd=work, env=env)
    run_logged([gcc, *flags, obj, SOURCE / "scalar.cpp", "-o", exe], work / "link.log", cwd=work, env=env)
    message = run_logged([exe], work / "run.log", cwd=work, env=env).stdout.strip()
    summary = re.fullmatch(r"cases=18 width=(\d+) feature=(\d+)", message)
    llvm = Path(windows["clang_cl"]["path"]).parent
    assembly = run_logged([llvm / "llvm-objdump.exe", "-d", "--no-show-raw-insn", obj], work / "simd.asm").stdout
    instructions = set(re.findall(r"^\s*[0-9a-f]+:\s+([a-z0-9]+)", assembly, re.MULTILINE))
    if (not summary or int(summary[1]) < 2 or not {"psubd", "pmuludq"} <= instructions or "pmulld" in instructions
            or any(op.startswith("v") for op in instructions)):
        raise SetupError("The std::simd probe did not reproduce all scalar cases with SSE2 and without AVX.")
    baseline = {}
    for name in ("msvc", "clang-cl"):
        selected = configuration(windows, name, 23, "release", None)
        compiler, _, native_env = native_commands(windows, selected)
        future = "/std:c++latest" if name == "msvc" else "/clang:-std=c++26"
        flags_26 = [future if flag.endswith("-std=c++23") or flag == "/std:c++23" else flag for flag in compiler]
        result = run_logged([*flags_26, "/EHsc", f"/Fo{work / (name + '.obj')}", source], work / f"{name}.log",
                            cwd=work, env=native_env, check=False)
        baseline[name] = {"configuration": selected, "experimental_language_flag": future, "exit": result.returncode,
                          "log": f"{name}.log", "compiled": result.returncode == 0}
    write_json(work / "std-simd.json", {
        "gcc": version, "flags": flags, "cases": 18, "isa": "x86-64 SSE2", "vector_width": int(summary[1]),
        "cpp_lib_simd": int(summary[2]) or None, "windows_toolchains": baseline,
        "verified_instructions": ["psubd", "pmuludq"], "binary_sha256": artifact_sha256(exe),
    })


def verify_sanitizer_availability(windows, work):
    clang_cl = Path(windows["clang_cl"]["path"])
    clang = clang_cl.with_name("clang.exe")
    triple = "x86_64-pc-windows-msvc"
    resource = Path(run_logged([clang, "-print-resource-dir"], work / "resource-dir.log").stdout.strip())
    runtime = sorted(path.name for path in (resource / "lib/windows").glob("clang_rt.*"))
    if not runtime:
        raise SetupError("Expected the compiler-rt directory for the installed Windows LLVM.")
    reports = {}
    for name, flag, runtime_name in (("MSan", "memory", "msan"), ("TSan", "thread", "tsan"),
                                     ("LSan", "leak", "lsan"), ("HWASan", "hwaddress", "hwasan"),
                                     ("DFSan", "dataflow", "dfsan"), ("TySan", "type", "tysan")):
        result = run_logged([clang, f"--target={triple}", f"-fsanitize={flag}", "-fsyntax-only",
                             FIXTURE / "ir_kernel.cpp"], work / f"{name}.log", check=False)
        reports[name] = {
            "driver_exit": result.returncode, "diagnostic": (result.stderr or result.stdout).strip(),
            "runtime_files": [filename for filename in runtime if filename.startswith(f"clang_rt.{runtime_name}")],
        }
    write_json(work / "sanitizer-availability.json", {
        "target": triple, "version": windows["clang_cl"]["version"], "resource_dir": str(resource),
        "sanitizers": reports,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    ir = actions.add_parser("ir")
    ir.add_argument("--llvm-sdk", type=Path, required=True)
    simd = actions.add_parser("std-simd")
    simd.add_argument("--gcc", type=Path, required=True, help="Path to experimental x64 GCC 16.2+ g++.exe")
    actions.add_parser("sanitizer-availability")
    args = parser.parse_args()
    try:
        work = args.work.resolve()
        work.mkdir(parents=True)
        if args.action == "ir":
            verify_ir(args.llvm_sdk.resolve(), work)
        else:
            windows = discover_profile_environment(args, read_manifest(args.manifest))
            if args.action == "std-simd":
                verify_std_simd(windows, args.gcc.resolve(), work)
            else:
                verify_sanitizer_availability(windows, work)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-future-tools: {error}", file=sys.stderr)
        return 1
    print(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
