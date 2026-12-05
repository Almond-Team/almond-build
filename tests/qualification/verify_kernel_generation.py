"""Verify ISPC rebuild inputs and a Conan build-context GA generator stub."""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from optimization_fixture import fingerprint, identity
from verify_windows import ROOT, native_commands

from almond_build.integrations.conan_graph import Conan, package_records, profiles, read_json, run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment, write_profiles
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


SOURCE = ROOT / "examples/qualification/kernel-generation"
ISPC_CACHE = ROOT / "build/tools/ispc/1.32.0/ispc-v1.32.0-windows/bin/ispc.exe"


def build_and_run(windows, selected, source, output, generated, extra_objects, arguments):
    compiler, linker, env = native_commands(windows, selected)
    obj = output / "probe.obj"
    exe = output / "probe.exe"
    run_logged([*compiler, "/EHsc", f"/I{generated}", f"/Fo{obj}", source], output / "compile.log",
               cwd=output, env=env)
    run_logged([*linker, f"/OUT:{exe}", f"/PDB:{exe.with_suffix('.pdb')}", obj, *extra_objects,
                "kernel32.lib"], output / "link.log", cwd=output, env=env)
    result = run_logged([exe, *arguments], output / "run.log", cwd=output, env=env)
    return fingerprint(exe), result.stdout.strip()


def generate_ispc(tool, version, source, isa, work):
    flags = ["--arch=x86-64", "--target-os=windows", f"--target={isa}", "-O2"]
    contract = {
        "tool": {**fingerprint(tool), "version": version}, "flags": flags, "source": fingerprint(source),
    }
    key = identity({**contract, "source": contract["source"]["sha256"]})[:16]
    directory = work / key
    receipt = directory / "generation.json"
    header = directory / "squared_difference.h"
    obj = directory / "kernel.obj"
    if receipt.is_file():
        existing = read_json(receipt)
        if existing["header"] != fingerprint(header) or existing["object"] != fingerprint(obj):
            raise SetupError(f"Cached ISPC artifacts changed in {directory}.")
        return directory, existing
    directory.mkdir()
    run_logged([tool, *flags, "-h", header, "-o", obj, source], directory / "ispc.log", cwd=directory)
    result = {**contract, "key": key, "isa": isa, "header": fingerprint(header), "object": fingerprint(obj)}
    write_json(receipt, result)
    return directory, result


def verify_ispc(windows, work, tool):
    work.mkdir()
    found = tool or shutil.which("ispc.exe") or ISPC_CACHE
    executable = Path(found).resolve(strict=True)
    version = run_logged([executable, "--version"], work / "version.log", cwd=work).stdout.strip()
    if "Implicit SPMD Program Compiler" not in version:
        raise SetupError(f"Did not get an ISPC version from {executable}.")
    selected = configuration(windows, "msvc", 20, "profile", None)
    source = SOURCE / "squared_difference.ispc"
    baseline = "sse2-i32x4"
    changed = work / "changed.ispc"
    original = source.read_text(encoding="utf-8")
    changed.write_text(original.replace("delta * delta", "3u * delta * delta"), encoding="utf-8")
    cases = []
    for path, isa, factor in ((source, baseline, 1), (changed, baseline, 3), (source, "avx2-i32x8", 1)):
        directory, generated = generate_ispc(executable, version, path, isa, work)
        saved = generate_ispc(executable, version, path, isa, work)
        if saved != (directory, generated):
            raise SetupError("ISPC same-input generation did not reuse the object.")
        binary, message = build_and_run(windows, selected, SOURCE / "ispc_probe.cpp", directory, directory,
                                        [generated["object"]["path"]], [factor, isa])
        if message != f"factor={factor} length=257":
            raise SetupError(f"Unexpected execution of ISPC fixture at {directory}.")
        cases.append({**generated, "executable": binary, "result": message})
    for field in ("object", "executable"):
        if len({case[field]["sha256"] for case in cases}) != 3:
            raise SetupError(f"ISPC inputs did not produce different {field} artifacts.")
    write_json(work / "ispc.json", {"configuration": selected, "variants": cases})


def verify_ga(windows, work):
    work.mkdir()
    conan = Conan(work / "cache")
    baseline = configuration(windows, "msvc", 20, "profile", None)
    initial = Path(write_profiles(work / "profiles", baseline, windows)["directory"])
    conan.run("create", SOURCE / "ga-stub", *profiles(initial), "--no-remote", log=work / "create.log")
    consumer = SOURCE / "ga-consumer"
    changed = work / "consumer"
    changed.mkdir()
    shutil.copyfile(consumer / "conanfile.py", changed / "conanfile.py")
    (changed / "kernel.json").write_text('{"fixture_value": 41}\n', encoding="utf-8")
    cases = []
    for variant, cppstd, path, expected in (("initial", 20, consumer, 37), ("changed", 20, changed, 41),
                                           ("cxx23", 23, consumer, 37)):
        selected = configuration(windows, "msvc", cppstd, "profile", None)
        profile_dir = Path(write_profiles(work / "profiles", selected, windows)["directory"])
        output = work / variant
        installed = conan.run("install", path, *profiles(profile_dir), "--no-remote", "-of", output,
                              "--build=never", "--format=json", log=work / f"conan-{variant}.log")
        graph = json.loads(installed.stdout)
        write_json(output / "graph.json", graph)
        records = package_records(graph)
        if len(records) != 1 or records[0]["context"] != "build" or not records[0]["full_reference"]:
            raise SetupError("The GA generator must resolve as a build-only package.")
        receipt = read_json(output / "ga-generation.json")
        if receipt["tool"]["context"] != "build" or receipt["target_abi"]["cppstd"] != str(cppstd):
            raise SetupError(f"Unexpected build-tool context or target ABI in {output}.")
        header = output / "generated_ga.hpp"
        hashes = receipt["sha256"]
        if hashes["kernel.json"] != artifact_sha256(path / "kernel.json") or (
                hashes["generated_ga.hpp"] != artifact_sha256(header) or
                hashes["abi.json"] != artifact_sha256(output / "abi.json")):
            raise SetupError(f"GA generator input or output receipts do not match {output}.")
        source = output / "consumer.cpp"
        source.write_text(
            '#include "generated_ga.hpp"\n#include <string_view>\n'
            f"static_assert(ga_fixture_value == {expected});\n"
            f'static_assert(std::string_view{{ga_fixture_target}} == "{hashes["abi.json"]}");\n'
            "int main() { return ga_fixture_value > 0 ? 0 : 1; }\n", encoding="utf-8",
        )
        binary, _ = build_and_run(windows, selected, source, output, output, [], [])
        cases.append({**receipt, "package": records[0], "executable": binary})
    if len({case["package"]["full_reference"] for case in cases}) != 1 or len({
            case["sha256"]["generated_ga.hpp"] for case in cases}) != 3:
        raise SetupError("One GA tool package must generate distinct outputs for changed inputs and target ABI.")
    write_json(work / "ga.json", {"variants": cases})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--ispc", type=Path)
    parser.add_argument("--only", choices=("ispc", "ga"))
    args = parser.parse_args()
    try:
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        work = args.work.resolve()
        work.mkdir(parents=True, exist_ok=False)
        if args.only != "ispc":
            verify_ga(windows, work / "ga")
        if args.only != "ga":
            verify_ispc(windows, work / "ispc", args.ispc)
    except (OSError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-kernel-generation: {error}", file=sys.stderr)
        return 1
    print(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
