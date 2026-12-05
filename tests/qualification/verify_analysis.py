"""Verify Windows C++ static analysis on compile-only qualification examples."""

import argparse
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from verify_windows import ROOT, native_commands

from almond_build.integrations.conan_graph import read_json, run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.tools import DEFAULT_MANIFEST, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments
from almond_build.resources import asset_root

SOURCE = ROOT / "examples/qualification/analysis"


def verify_msvc(windows, work):
    toolset = windows["msvc"]
    source = SOURCE / "uninitialized.cpp"
    sarif = work / "msvc.sarif"
    command = [
        toolset["path"], "/nologo", "/std:c++20", "/W4", "/c",
        "/analyze:only", "/analyze:log:format:sarif", "/analyze:log", str(sarif), str(source),
    ]
    env = {name: value for name, value in os.environ.items() if name.upper() not in {"CL", "_CL_"}}
    run_logged(command, work / "msvc.log", cwd=work, env=env)
    findings = [
        row for run in read_json(sarif)["runs"] for row in run["results"]
        if row.get("ruleId") == "C6001"
    ]
    if not findings:
        raise SetupError(f"MSVC /analyze omitted the expected C6001 finding. See {sarif}.")
    write_json(work / "msvc.json", {
        "toolset": toolset["toolset"], "compiler": toolset["version"], "command": command,
        "sarif": sarif.name, "findings": findings,
    })


def verify_tidy(windows, work):
    selected = configuration(windows, "clang-cl", 20, "debug", None)
    executable = Path(selected["compiler_path"]).with_name("clang-tidy.exe")
    arguments = [executable, "--config-file", asset_root() / "quality/.clang-tidy"]
    compiler = ["--", "--driver-mode=cl", *selected["compile_flags"], "/clang:-Wcast-align"]
    result = run_logged([*arguments, SOURCE / "numeric.cpp", *compiler], work / "tidy.log",
                        cwd=work, check=False)
    findings = parse_tidy(result.stdout + result.stderr)
    blocking = {
        "bugprone-narrowing-conversions", "bugprone-implicit-widening-of-multiplication-result",
        "clang-analyzer-core.BitwiseShift",
    }
    reporting = {
        "clang-diagnostic-cast-align", "cppcoreguidelines-pro-bounds-pointer-arithmetic",
        "readability-magic-numbers", "portability-simd-intrinsics",
    }
    if (not result.returncode or not blocking <= findings["error"] or not reporting <= findings["warning"]
            or reporting & findings["error"]):
        raise SetupError(f"Unexpected clang-tidy severities. See {work / 'tidy.log'}.")
    source = SOURCE / "scoped_exceptions.cpp"
    accepted = run_logged([*arguments, source, *compiler], work / "tidy-exceptions.log", cwd=work)
    exceptions = []
    for line, text in enumerate(source.read_text("utf-8").splitlines(), 1):
        match = re.search(r"NOLINTNEXTLINE\(([^)]+)\) -- (.+)", text)
        if match:
            exceptions.append({"line": line + 1, "checks": match[1].split(","), "reason": match[2]})
    suppressed = {check for item in exceptions for check in item["checks"]}
    if len(exceptions) != 3 or suppressed & parse_tidy(accepted.stdout + accepted.stderr)["warning"]:
        raise SetupError(f"Expected scoped clang-tidy exceptions. See {work / 'tidy-exceptions.log'}.")
    write_json(work / "tidy.json", {
        "toolchain": selected["key"], "errors": sorted(findings["error"]),
        "warnings": sorted(findings["warning"]), "exceptions": exceptions,
    })


def parse_tidy(output):
    findings = {"error": set(), "warning": set()}
    for severity, checks in re.findall(r": (warning|error): [^\n]*\[([^\[\]\n]+)\]", output):
        findings[severity].update(checks.split(","))
    return findings


def verify_analyzers(windows, work, cppcheck):
    clang = Path(windows["clang_cl"]["path"]).with_name("clang.exe")
    sarif = work / "clang-static-analyzer.sarif"
    command = [clang, "--analyze", "--target=x86_64-pc-windows-msvc", "-std=c++20",
               "-Xanalyzer", "-analyzer-output=sarif", "-o", sarif, SOURCE / "uninitialized.cpp"]
    run_logged(command, work / "clang-static-analyzer.log", cwd=work)
    findings = {item["ruleId"] for run in read_json(sarif)["runs"] for item in run["results"]}
    if "core.uninitialized.UndefReturn" not in findings:
        raise SetupError(f"Clang Static Analyzer did not report the expected return path. See {sarif}.")

    version = run_logged([cppcheck, "--version"], work / "cppcheck-version.log").stdout.strip()
    xml = work / "cppcheck.xml"
    result = run_logged([
        cppcheck, "--enable=warning,style,performance,portability", "--std=c++20", "--platform=win64",
        "--xml", "--xml-version=2", "--quiet", SOURCE / "uninitialized.cpp", SOURCE / "numeric.cpp",
    ], None, cwd=work)
    xml.write_text(result.stderr, encoding="utf-8")
    cppcheck_findings = {item.attrib["id"] for item in ET.parse(xml).iterfind("./errors/error")}
    if not {"uninitvar", "truncLongCastReturn", "shiftTooManyBits", "dangerousTypeCast"} <= cppcheck_findings:
        raise SetupError(f"Cppcheck omitted expected independent findings. See {xml}.")
    write_json(work / "analyzers.json", {
        "clang-static-analyzer": {"version": windows["clang_cl"]["version"], "report": sarif.name,
                                  "findings": sorted(findings)},
        "cppcheck": {"version": version, "executable": str(cppcheck), "report": xml.name,
                     "findings": sorted(cppcheck_findings)},
    })


def discover_pvs(work, executable, license_file):
    path = executable or shutil.which("PVS-Studio_Cmd.exe")
    if not path or not Path(path).is_file():
        raise SetupError("PVS-Studio installation unavailable. Pass --pvs-studio with PVS-Studio_Cmd.exe.")
    if not license_file or not license_file.is_file():
        raise SetupError(
            f"PVS-Studio found at {Path(path).resolve()}. License unavailable for this check. "
            "Pass --pvs-license-file with the configured license file."
        )
    write_json(work / "pvs-studio.json", {
        "executable": str(Path(path).resolve()), "license_file_present": True, "status": "discovered",
    })


def verify_iwyu(windows, work, iwyu):
    selected = configuration(windows, "clang-cl", 20, "debug", None)
    compiler, _, env = native_commands(windows, selected)
    clang = Path(selected["compiler_path"]).with_name("clang.exe")
    resource = run_logged([clang, "-print-resource-dir"], work / "llvm-resource-dir.log").stdout.strip()
    common = ["--target=x86_64-pc-windows-msvc", "-std=c++20", f"-resource-dir={resource}",
              *(f"-I{flag[2:]}" for flag in compiler if flag.startswith("/I"))]
    version = run_logged([iwyu, "--version"], work / "iwyu-version.log").stdout.strip()
    header = run_logged([iwyu, *common, "-Xiwyu", "--check_also=*include_probe.hpp", SOURCE / "include_probe.cpp"],
                        work / "header.log", cwd=work, env=env, check=False)
    if "include_probe.hpp should remove these lines" not in header.stderr or "#include <vector>" not in header.stderr:
        raise SetupError(f"IWYU omitted the expected header suggestion. See {work / 'header.log'}.")
    modules = ROOT / "examples/qualification/native"
    pcm = work / "partition.pcm"
    run_logged([clang, *common, "--precompile", modules / "modules/partition.cppm", "-o", pcm],
               work / "clang-partition.log", cwd=work, env=env)
    partition = f"-fmodule-file=almond.qualification:partition={pcm}"
    command = [*common, f"-I{modules / 'core/include'}", partition, modules / "modules/qualification.cppm"]
    run_logged([clang, "-fsyntax-only", *command], work / "clang-module.log", cwd=work, env=env)
    module = run_logged([iwyu, *command], work / "iwyu-module.log", cwd=work, env=env, check=False)
    errors = re.findall(r"^.*(?:fatal )?error: .+$", module.stdout + module.stderr, re.MULTILINE)
    write_json(work / "iwyu.json", {
        "version": version, "build_toolchain": selected["compiler_version"], "header_report": "header.log",
        "module": {"translation_unit": str(command[-1]), "exit": module.returncode, "errors": errors,
                   "report": "iwyu-module.log", "compiler_accepts_input": True},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--tool", choices=("msvc", "tidy", "standalone", "pvs-discovery", "iwyu"), default="msvc")
    parser.add_argument("--cppcheck", type=Path, help="Cppcheck executable for the standalone analysis")
    parser.add_argument("--pvs-studio", type=Path, help="Discover this PVS-Studio CLI without running it")
    parser.add_argument("--pvs-license-file", type=Path, help="Check presence of an explicitly selected license file")
    parser.add_argument("--iwyu", type=Path, help="Include What You Use executable for header and module analysis")
    args = parser.parse_args()
    try:
        work = args.work.resolve()
        work.mkdir(parents=True, exist_ok=False)
        if args.tool == "pvs-discovery":
            discover_pvs(work, args.pvs_studio, args.pvs_license_file)
        else:
            windows = discover_profile_environment(args, read_manifest(args.manifest))
            if args.tool == "msvc":
                verify_msvc(windows, work)
            elif args.tool == "tidy":
                verify_tidy(windows, work)
            elif args.tool == "iwyu":
                if not args.iwyu or not args.iwyu.is_file():
                    raise SetupError("Pass --iwyu with the Include What You Use executable.")
                verify_iwyu(windows, work, args.iwyu.resolve())
            elif not args.cppcheck or not args.cppcheck.is_file():
                raise SetupError("Pass --cppcheck with the executable for standalone analysis.")
            else:
                verify_analyzers(windows, work, args.cppcheck.resolve())
    except (SetupError, OSError, ValueError, ET.ParseError, subprocess.SubprocessError) as error:
        print(f"verify-analysis: {error}", file=sys.stderr)
        return 1
    print(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
