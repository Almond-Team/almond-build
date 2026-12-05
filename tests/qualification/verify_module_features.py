"""Probe standard-library modules and header units separately on Windows."""

import json
import os
import shutil
import sys
from pathlib import Path

from verify_windows import ROOT, checked, execute

from almond_build.integrations.xmake_config import xmake_environment, xmake_executable

SOURCE = ROOT / "examples/qualification/builtin-bazel"
TARGETS = ("standard_library_import", "header_unit_import")


def outcome(result):
    return {"exit_code": result.returncode, "output": result.stdout}


def verify():
    work = ROOT / "build/q/features"
    work.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment.setdefault("CONAN_HOME", str(work / "conan"))
    conan = shutil.which("conan")
    if not conan:
        raise RuntimeError("Conan is missing.")
    python = sys.executable
    checked([conan, "export", ROOT / "conan/almond-build"], ROOT, environment)
    results = []
    for compiler in ("msvc", "clang-cl"):
        for standard in (20, 23):
            prepared = json.loads(checked([
                python, "-B", ROOT / "scripts/doctor.py", "--toolchain-only", "--write-profiles",
                "--compiler", compiler, "--cppstd", standard,
            ], ROOT, environment))
            output = work / f"{compiler}-{standard}"
            profiles = prepared["profiles"]
            checked([conan, "build", SOURCE, "-pr:h", profiles["host"], "-pr:b", profiles["build"],
                     "-of", output, "--no-remote"], ROOT, environment)
            receipt = next(output.rglob("almond-toolchain.json"))
            _, build_env = xmake_environment(receipt.parent)
            for target in TARGETS:
                built = execute([xmake_executable(build_env), "build", "-y", target], SOURCE, build_env)
                xmake_result = outcome(built)
                if not built.returncode:
                    executable = next(output.rglob(target + ".exe"))
                    xmake_result["run"] = outcome(execute([executable], SOURCE, build_env))
                bazel_result = outcome(execute([
                    python, "-B", ROOT / "scripts/bazel.py", "--workspace", SOURCE, "--offline",
                    "--configuration", profiles["selection"], "--output-user-root", ROOT / "build/q/bazel-out",
                    "--", "run", "--lockfile_mode=off", "--experimental_cpp_modules", "//:" + target,
                ], ROOT, environment))
                print(compiler, standard, target, "Xmake", xmake_result["exit_code"],
                      "Bazel", bazel_result["exit_code"], flush=True)
                results.append({"compiler": compiler, "cppstd": standard, "feature": target,
                                "xmake": xmake_result, "bazel": bazel_result})
                (work / "report.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    verify()
