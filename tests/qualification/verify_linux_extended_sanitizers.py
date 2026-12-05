"""Verify selected compiler-rt diagnostics in a disposable Linux test environment."""

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.tools import artifact_sha256
from almond_build.integrations.windows import SetupError


SOURCE = ROOT / "examples/qualification/instrumentation/linux/extended.cpp"
CASES = {
    "hwaddress": ("HWASAN", "hwasan", "HWAddressSanitizer: tag-mismatch"),
    "dataflow": ("DFSAN", "dfsan", "value=21 label=1"),
    "type": ("TYSAN", "tysan", "TypeSanitizer: type-aliasing-violation"),
}


def verify_case(clang, linker, mode, work):
    define, runtime, diagnostic = CASES[mode]
    target = run_logged([clang, "-dumpmachine"], None).stdout.strip()
    version = run_logged([clang, "--version"], None).stdout.splitlines()[0]
    binary = work / mode
    flags = ["-std=c++20", "-O1", "-g", "-fPIE", "-pie", "-Wl,-t",
             f"-fsanitize={mode}", f"-DALMOND_{define}"]
    linker_version = None
    if linker:
        flags.append(f"--ld-path={linker}")
        linker_version = run_logged([linker, "--version"], None).stdout.splitlines()[0]
    elif mode == "hwaddress" and target.startswith("x86_64"):
        flags.append("-Wl,--no-relax")
    link = run_logged([clang, *flags, SOURCE, "-o", binary], work / "build.log")
    pattern = rf"^[ \t]*(/[^\n]*libclang_rt\.{runtime}-[^/\s]+\.a)(?:\([^\n]*\))?[ \t]*$"
    archives = set(re.findall(pattern, link.stdout, re.MULTILINE))
    if len(archives) != 1:
        raise SetupError(f"Expected one linked compiler-rt archive for {mode}. See {work / 'build.log'}.")
    env = {key: value for key, value in os.environ.items()
           if key not in {"LD_PRELOAD", "LD_LIBRARY_PATH", "HWASAN_OPTIONS", "DFSAN_OPTIONS", "TYSAN_OPTIONS"}}
    clean = run_logged([binary], work / "clean.log", env=env, timeout=60)
    if clean.stdout.strip() != "clean=7":
        raise SetupError(f"The clean {mode} fixture did not produce its expected result.")
    result = run_logged([binary, "diagnostic"], work / "diagnostic.log", env=env, check=False, timeout=60)
    wrong_exit = (mode == "dataflow" and result.returncode != 0
                  or mode == "hwaddress" and result.returncode <= 0)
    if diagnostic not in result.stdout + result.stderr or wrong_exit:
        raise SetupError(f"Missing expected {mode} diagnostic. See {work / 'diagnostic.log'}.")
    archive = Path(archives.pop())
    return {"target": target, "kernel": platform.release(), "compiler_version": version, "mode": mode,
            "linker_version": linker_version, "flags": flags, "runtime": str(archive),
            "runtime_sha256": artifact_sha256(archive),
            "diagnostic": diagnostic, "diagnostic_exit": result.returncode}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clang", default="clang++")
    parser.add_argument("--linker", help="Select an ELF linker executable such as ld.lld-16")
    parser.add_argument("--mode", action="append", required=True, choices=tuple(CASES))
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    try:
        driver = shutil.which(args.clang)
        if sys.platform != "linux" or not driver:
            raise SetupError("This fixture requires a Linux Clang C++ driver.")
        linker = shutil.which(args.linker) if args.linker else None
        if args.linker and not linker:
            raise SetupError(f"Cannot find the selected ELF linker {args.linker!r}.")
        work = args.work.resolve()
        work.mkdir(parents=True)
        results = {}
        for mode in dict.fromkeys(args.mode):
            part = work / mode
            part.mkdir()
            results[mode] = verify_case(driver, linker, mode, part)
        write_json(work / "extended-sanitizers.json", results)
    except (OSError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-linux-extended-sanitizers: {error}", file=sys.stderr)
        return 1
    print(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
