"""Verify Linux x64 sanitizer runtimes and reject reuse of incompatible Conan package IDs."""

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from almond_build.integrations.conan_graph import Conan, package_records, profiles, run_logged, write_json
from almond_build.integrations.tools import artifact_sha256
from almond_build.integrations.windows import SetupError


SOURCE = ROOT / "examples/qualification/instrumentation/linux"
REFERENCE = "almond-qual-linux-sanitizer/0.1.0"
DIAGNOSTICS = {
    "memory": ("msan", "MemorySanitizer: use-of-uninitialized-value"),
    "thread": ("tsan", "ThreadSanitizer: data race"),
    "leak": ("lsan", "LeakSanitizer: detected memory leaks"),
}


def variant(conan, profile, work, mode, version, resource):
    arguments = [*profile, "-o", f"{REFERENCE}:instrumentation={mode}", "--no-remote"]
    install = ["install", "--requires", REFERENCE, *arguments, "--build=never", "-of", work / "install"]
    if mode != "none":
        missing = conan.run(*install, log=work / "missing.log", check=False)
        if not missing.returncode or "Missing" not in missing.stderr:
            raise SetupError(f"The baseline package incorrectly satisfied {mode}. See {work / 'missing.log'}.")
    built = conan.run("create", SOURCE, *arguments, "--format=json")
    write_json(work / "graph.json", json.loads(built.stdout))
    conan.run(*install, log=work / "cached-install.log")
    records = [row for row in package_records(json.loads(built.stdout))
               if row["context"] == "host" and row["reference"] == REFERENCE]
    if len(records) != 1:
        raise SetupError(f"Expected one host package for {REFERENCE}. See {work / 'graph.json'}.")
    record = records[0]
    if record["options"]["instrumentation"] != mode or not record["full_reference"]:
        raise SetupError(f"Conan did not resolve the exact {mode} application variant.")
    package = Path(conan.run("cache", "path", record["full_reference"]).stdout.strip())
    binary = package / "bin/almond_sanitizer"
    library = package / "lib/libalmond_sanitizer.so"
    run_logged(["readelf", "--dyn-syms", "--wide", library], work / "abi.log")
    abi = (work / "abi.log").read_text(encoding="utf-8")
    if not re.search(r"\bFUNC\s+GLOBAL\s+DEFAULT\s+\d+\s+almond_sanitizer_probe$", abi, re.MULTILINE):
        raise SetupError(f"The packaged shared library omitted the test C ABI in {mode}.")
    env = {key: value for key, value in os.environ.items()
           if key not in {"LD_PRELOAD", "LD_LIBRARY_PATH", "MSAN_OPTIONS", "TSAN_OPTIONS", "LSAN_OPTIONS"}}
    clean = run_logged([binary], work / "clean.log", env=env, timeout=30)
    if clean.stdout.strip() != "clean=7":
        raise SetupError(f"The clean {mode} package did not return 7.")
    result = {"package": record, "abi_symbol": "almond_sanitizer_probe", "clean": clean.stdout.strip(),
              "binary_sha256": artifact_sha256(binary), "library_sha256": artifact_sha256(library)}
    if mode != "none":
        suffix, diagnostic = DIAGNOSTICS[mode]
        archive = resource / f"lib/linux/libclang_rt.{suffix}-x86_64.a"
        fault = run_logged([binary, "diagnostic"], work / "diagnostic.log", env=env, check=False, timeout=30)
        if not fault.returncode or diagnostic not in fault.stderr:
            raise SetupError(f"Missing {diagnostic}. See {work / 'diagnostic.log'}.")
        result.update(runtime=str(archive), runtime_sha256=artifact_sha256(archive),
                      compiler_version=version, exit=fault.returncode, diagnostic=diagnostic)
    return result


def verify(clang, work):
    version = run_logged([clang, "--version"], work / "clang.log").stdout.splitlines()[0]
    major = re.search(r"clang version (\d+)", version)
    if not major:
        raise SetupError(f"Cannot read Clang version from {version!r}.")
    resource = Path(run_logged([clang, "-print-resource-dir"], work / "resource-dir.log").stdout.strip())
    settings = ("[settings]\nos=Linux\narch=x86_64\ncompiler=clang\n"
                f"compiler.version={major[1]}\ncompiler.cppstd=20\ncompiler.libcxx=libstdc++11\nbuild_type=Debug\n"
                f"[conf]\ntools.build:compiler_executables={json.dumps({'cpp': str(clang)})}\n")
    for name in ("host", "build"):
        (work / f"{name}.profile").write_text(settings, encoding="utf-8")
    profile = profiles(work)
    conan = Conan(work / "conan")
    records = {}
    for mode in ("none", *DIAGNOSTICS):
        directory = work / mode
        directory.mkdir()
        records[mode] = variant(conan, profile, directory, mode, version, resource)
    if (len({value["package"]["package_id"] for value in records.values()}) != len(records)
            or len({value["package"]["recipe_revision"] for value in records.values()}) != 1
            or len({value["binary_sha256"] for value in records.values()}) != len(records)):
        raise SetupError("Expected distinct cached binaries from one sanitizer recipe revision.")
    write_json(work / "linux-sanitizers.json", {"target": "Linux x86_64", "kernel": platform.release(),
                                              "compiler": version, "variants": records})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clang", default="clang++")
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    try:
        path = shutil.which(args.clang)
        if sys.platform != "linux" or platform.machine() != "x86_64" or not path:
            raise SetupError("Linux x86_64 and an available Clang C++ driver are required.")
        work = args.work.resolve()
        work.mkdir(parents=True)
        verify(Path(path).absolute(), work)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-linux-sanitizers: {error}", file=sys.stderr)
        return 1
    print(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
