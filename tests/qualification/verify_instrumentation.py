"""Qualify Windows sanitizers, Conan binary isolation, and LLVM source coverage."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from verify_windows import ROOT, verify_pdb

from almond_build.integrations.conan_graph import Conan, graph_error, package_records, packages, profiles, read_json, run_logged
from almond_build.integrations.conan_graph import write_json
from almond_build.integrations.instrumentation import ASAN_DLL, UNSUPPORTED
from almond_build.integrations.tools import artifact_sha256
from almond_build.integrations.windows import SetupError
from almond_build.integrations.xmake_config import xmake_environment
from llvm_coverage import KIND, collect, llvm_export, merge

SOURCE = ROOT / "examples/qualification/instrumentation"
LIBRARY = "almond-qual-diagnostics"
EXTERNAL = "almond-qual-external"
SYMBOL_CASES = {
    "address": ("asan", "ERROR: AddressSanitizer: use-after-poison", "address_control"),
    "undefined": ("ubsan", "runtime error: signed integer overflow", "overflow_control"),
}
EXCLUDED_HEADER = r"(^|[/\\])external[/\\]coefficient\.hpp$"


def stage(workspace):
    shutil.copytree(SOURCE / "consumer", workspace)
    for patch in (SOURCE.parent / "builtin-bazel").glob("rules_cc-*.patch"):
        shutil.copyfile(patch, workspace / patch.name)


def boundaries(graph):
    if issue := graph_error(graph):
        raise SetupError(f"Invalid Conan graph: {issue}")
    configuration = {
        (node["context"], node["ref"].split("#")[0]): node.get("info", {}).get("conf", {})
        for node in packages(graph)
    }
    rows = package_records(graph)
    for row in rows:
        conf = configuration[(row["context"], row["reference"])]
        row["instrumentation"] = conf.get("user.almond:instrumentation", "none")
    return rows


def find_package(rows, name):
    matches = [row for row in rows if row["context"] == "host" and row["reference"].split("/")[0] == name]
    if len(matches) != 1:
        raise SetupError(f"Expected exactly one host package for {name}.")
    return matches[0]


def check_cache(workspace, report, conan, selected):
    if selected["compiler"] != "clang-cl" or selected["runtime"] != "static":
        raise SetupError("The Conan cache audit requires clang-cl and --runtime static for all four modes.")
    modes = ("release-debug-info", "asan", "ubsan", "asan-ubsan")
    entries = {}
    for mode in modes:
        command = [sys.executable, "-B", ROOT / "scripts/doctor.py", "--toolchain-only", "--write-profiles",
                   "--profile-dir", workspace.parent / "p", "--compiler", selected["compiler"],
                   "--cppstd", selected["cppstd"], "--runtime", selected["runtime"], "--mode", mode]
        if mode != modes[0]:
            command += ["--instrument-package", LIBRARY]
        profile = run_logged(command, report / f"profile-{mode}.log")
        arguments = [*profiles(Path(json.loads(profile.stdout)["profiles"]["directory"])), "--no-remote"]
        destination = workspace.parent / "i" / mode
        install = ["install", workspace, *arguments, "-of", destination]
        if mode != modes[0]:
            result = conan.run(*install, "--build=never", log=report / f"missing-{mode}.log", check=False)
            missing = boundaries(conan.graph(workspace, arguments, report / f"missing-{mode}.json"))
            package = find_package(missing, LIBRARY)
            if (not result.returncode or package["binary"] != "Missing"
                    or package["package_id"] not in result.stderr):
                raise SetupError(f"Conan did not reject the cached baseline for {mode}. See {report}.")
        conan.run(*install, "--build=missing", log=report / f"build-{mode}.log")
        conan.run(*install, "--build=never", log=report / f"cached-{mode}.log")
        entries[mode] = boundaries(conan.graph(workspace, arguments, report / f"graph-{mode}.json"))
    libraries = [find_package(rows, LIBRARY) for rows in entries.values()]
    external = [find_package(rows, EXTERNAL) for rows in entries.values()]
    first = libraries[0]
    if (len({row["package_id"] for row in libraries}) != len(modes)
            or any(row["settings"] != first["settings"] or row["recipe_revision"] != first["recipe_revision"]
                   or not row["full_reference"] for row in libraries)
            or [row["instrumentation"] for row in libraries] != ["none", *modes[1:]]
            or len({row["full_reference"] for row in external}) != 1
            or any(row["instrumentation"] != "none" for row in external)):
        raise SetupError(f"Conan instrumentation scope or cache identity mismatch. See {report}.")
    write_json(report / "package-ids.json", entries)
    check_unsupported(report, selected)


def check_unsupported(report, selected):
    for mode, name in UNSUPPORTED.items():
        result = run_logged(
            [sys.executable, "-B", ROOT / "scripts/doctor.py", "--toolchain-only", "--write-profiles",
             "--compiler", selected["compiler"], "--mode", mode],
            report / f"unsupported-{mode}.log", check=False,
        )
        if not result.returncode or not all(word in result.stderr for word in (
            name, selected["compiler"], selected["compiler_version"], "Windows x64", "runtime",
        )):
            raise SetupError(f"Expected an explicit {name} toolchain diagnostic. See {report}.")


def check_msvc_asan_actions(log, report):
    lines = log.read_text("utf-8").splitlines()
    compile = [line for line in lines if "cl.exe\" -c" in line and line.endswith(" main.cpp")]
    link = [line for line in lines if "link.exe\" -nologo" in line and "diagnostics.exe" in line]
    if (len(compile) != 1 or len(link) != 1 or "/fsanitize=address" not in compile[0]
            or re.search(r"\s[/-](?:(?i:RTC)\w*|ZI)(?:\s|$)", compile[0])
            or "/INCREMENTAL:NO" not in link[0]
            or re.search(r"\s[/-]INCREMENTAL(?::YES)?(?:\s|$)", link[0], re.IGNORECASE)):
        raise SetupError(f"MSVC ASan emitted incompatible compile/link flags. See {log}.")
    write_json(report / "msvc-asan-actions.json", {"compile": compile[0], "link": link[0]})


def runtime_environment(prepared, llvm, env):
    symbolizer = llvm / "llvm-symbolizer.exe"
    return env | {
        "PATH": os.pathsep.join([*prepared["runtime_dirs"], str(llvm), env.get("PATH", "")]),
        "ASAN_OPTIONS": "symbolize=1:abort_on_error=0",
        "ASAN_SYMBOLIZER_PATH": str(symbolizer),
        "ASAN_VCASAN_DEBUGGING": "0",
        "UBSAN_OPTIONS": "print_stacktrace=1:report_error_type=1",
        "UBSAN_SYMBOLIZER_PATH": str(symbolizer),
    }


def check_binary(exe, report, selected, llvm, env):
    report.mkdir()
    pdb = exe.with_suffix(".pdb")
    result = {"binary": str(exe), "pdb": verify_pdb(exe, pdb, llvm, exe.parent, env), "cases": []}
    mode = selected["mode"]
    if mode == "coverage":
        manifest = collect(exe, llvm, selected["key"], (("left", ["left"]), ("right", ["right"])),
                           report / "raw", env)
        result["coverage_inputs"] = str(manifest)
        result["coverage"] = str(check_coverage(exe, llvm, selected, manifest, report))
    else:
        run_logged([exe, "left"], report / "healthy.log", env=env)
        for sanitizer in selected["diagnostic"]["sanitizers"]:
            case, diagnostic, function = SYMBOL_CASES[sanitizer]
            log = report / f"{case}.log"
            run = run_logged([exe, case], log, env=env, check=False)
            if (not run.returncode or diagnostic not in run.stderr
                    or not re.search(rf"{function}.*diagnostic_probe\.cpp:\d+", run.stderr)):
                raise SetupError(f"Expected a symbolized {case} diagnostic from {exe}. See {log}.")
            result["cases"].append({"case": case, "exit_code": run.returncode, "log": str(log)})
        if "address" in selected["diagnostic"]["sanitizers"]:
            imports = run_logged([llvm / "llvm-readobj.exe", "--coff-imports", exe], report / "imports.log")
            if not re.search(r"clang_rt\.asan_(?:dbg_)?dynamic-x86_64\.dll", imports.stdout, re.IGNORECASE):
                raise SetupError(f"No import of the expected ASan runtime ({ASAN_DLL}) in {exe}.")
    symbols = report / "symbols"
    symbols.mkdir()
    for path in (exe, pdb):
        shutil.copy2(path, symbols / path.name)
    return result


def check_coverage(exe, llvm, selected, manifest, report):
    output = report / "coverage"
    coverage = merge(exe, llvm, selected["key"], [manifest], output, exclude=[EXCLUDED_HEADER])
    unfiltered = llvm_export(llvm, exe, output / "coverage.profdata", report / "unfiltered.log")
    raw_names = [file["filename"] for item in unfiltered["data"] for file in item["files"]]
    items = read_json(coverage)["data"]
    files = [file for item in items for file in item["files"]]
    source = next((file for file in files if Path(file["filename"]).name == "diagnostic_probe.cpp"), None)
    markers = ("return external::scaled(-value) + 1;", "return external::scaled(value) + 2;")
    text = (SOURCE / "library/src/diagnostic_probe.cpp").read_text("utf-8").splitlines()
    expected = {number for number, line in enumerate(text, 1) if any(marker in line for marker in markers)}
    if not source:
        raise SetupError(f"Coverage omitted the qualification library. See {coverage}.")
    listing = run_logged([llvm / "llvm-cov.exe", "show", exe, f"--instr-profile={output / 'coverage.profdata'}",
                          source["filename"]], report / "covered-lines.log").stdout
    covered = {int(line) for line, count in re.findall(r"(?m)^\s*(\d+)\|\s*(\d+)\|", listing) if int(count)}
    functions = [entry for item in items for entry in item["functions"]]
    if (len(expected) != len(markers) or not expected <= covered
            or not any(re.search(EXCLUDED_HEADER, name) for name in raw_names)
            or any(re.search(EXCLUDED_HEADER, file["filename"]) for file in files)
            or any(re.search(EXCLUDED_HEADER, entry["filenames"][0]) for entry in functions)):
        raise SetupError(f"Expected both branches and exclusion of the external header. See {coverage}.")
    return coverage


def require_rejected(exe, llvm, selected, manifests, output, message):
    try:
        merge(exe, llvm, selected["key"], manifests, output)
    except SetupError as error:
        if message in str(error):
            write_json(output.parent / f"{output.name}.json", {"diagnostic": str(error)})
            return
        raise
    raise SetupError(f"Unexpectedly accepted incompatible coverage data at {output}.")


def check_incompatible_coverage(executables, results, llvm, selected, report, env):
    xmake, bazel = executables
    manifest = Path(results["xmake"]["coverage_inputs"])
    require_rejected(bazel, llvm, selected, [manifest], report / "wrong-binary", "binary ID")
    directory = report / "pgo-control"
    directory.mkdir()
    pgo = directory / "pgo.exe"
    run_logged([selected["compiler_path"], "/nologo", "/MD", "/clang:-std=c++20",
                "/clang:-fprofile-generate", f"/Fe{pgo}", ROOT / "tests/windows/cpp20.cpp"],
               directory / "build.log", cwd=directory, env=env)
    profile = directory / "pgo.profraw"
    run_logged([pgo], directory / "run.log", cwd=directory, env=env | {"LLVM_PROFILE_FILE": str(profile)})
    # Supply the actual IR profile under a coverage manifest to exercise payload validation.
    receipt = directory / "coverage-inputs.json"
    write_json(receipt, {"kind": KIND, "configuration": selected["key"], "binary_sha256": artifact_sha256(xmake),
                         "profiles": [{"case": "pgo", "file": profile.name, "sha256": artifact_sha256(profile)}]})
    require_rejected(xmake, llvm, selected, [receipt], report / "wrong-kind", "incompatible profile type")


def verify(args):
    args.work.mkdir(parents=True, exist_ok=False)
    workspace = args.work / "s"
    stage(workspace)
    report = args.work / "report"
    selection_path = args.profile_dir / "selection.json"
    selected = read_json(selection_path)
    if not selected.get("diagnostic") or selected["instrument_packages"] != [LIBRARY]:
        raise SetupError(f"Select an instrumentation profile with --instrument-package {LIBRARY}.")
    profiles_dir = report / "profiles"
    profiles_dir.mkdir(parents=True)
    for name in ("selection.json", "host.profile", "build.profile"):
        shutil.copyfile(args.profile_dir / name, profiles_dir / name)
    conan = Conan(args.work / "c", xmake_root=args.work / "xg")
    for name, recipe in (("integration", ROOT / "conan/almond-build"), ("external", SOURCE / "external"),
                         ("library", SOURCE / "library")):
        conan.run("export", recipe, "--no-remote", log=report / f"export-{name}.log")
    if args.check_cache:
        check_cache(workspace, report / "cache", conan, selected)
    arguments = [*profiles(args.profile_dir), "--no-remote"]
    conan.run("build", workspace, *arguments, "-of", workspace, "--build=missing", log=report / "conan-build.log")
    rows = boundaries(conan.graph(workspace, arguments, report / "conan-graph.json"))
    if (find_package(rows, LIBRARY)["instrumentation"] != selected["mode"]
            or find_package(rows, EXTERNAL)["instrumentation"] != "none"):
        raise SetupError(f"The host graph does not match the instrumentation scope. See {report}.")
    if selected["compiler"] == "msvc":
        check_msvc_asan_actions(report / "conan-build.log", report)
    metadata = workspace / "build/conan"
    prepared, env = xmake_environment(metadata)
    llvm = Path(selected["compiler_path"]).parent if selected["compiler"] == "clang-cl" else args.llvm
    if llvm is None:
        raise SetupError("Pass --llvm with the matching llvm-symbolizer, llvm-readobj and llvm-pdbutil for MSVC.")
    env = runtime_environment(prepared, llvm, env)
    xmake = Path(prepared["builddir"]) / "diagnostics.exe"
    results = {"xmake": check_binary(xmake, report / "xmake", selected, llvm, env)}
    bazel = [sys.executable, "-B", ROOT / "scripts/bazel.py", "--workspace", workspace,
             "--configuration", selection_path, "--conan-dir", metadata,
             "--output-user-root", args.bazel_root or args.work / "bo",
             *(["--offline"] if args.offline else []), "--"]
    try:
        run_logged([*bazel, "build", "--lockfile_mode=off", "--subcommands", "//:diagnostics"],
                   report / "bazel-build.log", env=conan.env)
        bin_path = run_logged([*bazel, "info", "--lockfile_mode=off", "bazel-bin"],
                              report / "bazel-bin.log", env=conan.env).stdout.strip()
        bazel_exe = Path(bin_path) / "diagnostics.exe"
        results["bazel"] = check_binary(bazel_exe, report / "bazel", selected, llvm, env)
        if selected["mode"] == "coverage":
            check_incompatible_coverage((xmake, bazel_exe), results, llvm, selected, report, env)
    finally:
        run_logged([*bazel, "shutdown"], report / "bazel-shutdown.log", env=conan.env, check=False)
    write_json(report / "instrumentation.json", {"configuration": selected["key"], "mode": selected["mode"],
                                                "packages": rows, "builders": results})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--profile-dir", type=Path, required=True)
    parser.add_argument("--llvm", type=Path, help="Directory with LLVM tools for MSVC symbolization")
    parser.add_argument("--bazel-root", type=Path)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--check-cache", action="store_true", help="Audit clang-cl package ID and cached modes")
    args = parser.parse_args()
    args.work = args.work.resolve()
    args.profile_dir = args.profile_dir.resolve()
    try:
        verify(args)
    except (SetupError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"verify-instrumentation: {error}", file=sys.stderr)
        return 1
    print(args.work / "report")
    return 0


if __name__ == "__main__":
    sys.exit(main())
