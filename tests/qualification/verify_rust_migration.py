"""Migrate the original managed Almond Math fixture and verify linked consumers."""

import argparse
import json
import os
import shutil
from pathlib import Path

from verify_cli import ROOT, call
from verify_cli_migration import solution_projects
from verify_rust_managed import ide_environment


FIXTURE = ROOT / "examples/qualification/managed-almond-math"
GUID = "{FB4D0D95-D3F3-4E44-BA3A-1DA17AC57BF2}"


def verify(args):
    work = args.work.resolve()
    root = work / "w"
    shutil.copytree(FIXTURE, root)
    original = (root / "almond.toml").read_bytes()
    env = {**os.environ, "CONAN_HOME": str(work / "h"), "ALMOND_XMAKE_PATH": str(args.xmake.resolve()),
           "ALMOND_CONAN_PATH": str(args.conan.resolve()), "PYTHONUTF8": "1",
           "ALMOND_BAZEL_OUTPUT_ROOT": str(work / "bazel-cache")}
    call([args.conan.resolve(), "export", root / "provider", "--no-remote"], root, env, work / "export.log")
    (root / "previous.sln").write_text(
        'Microsoft Visual Studio Solution File, Format Version 12.00\n'
        'Project("{8BC9CEB8-8B4A-11D0-8D11-00A0C91BC942}") = "math", "math.vcxproj", '
        f'"{GUID}"\nEndProject\n', encoding="utf-8",
    )

    def almond(label, *arguments):
        return json.loads(call(
            [args.almond.resolve(), "--workspace", root,
             *(("--bazel-path", args.bazel.resolve()) if args.bazel else ()), *arguments],
            root, env, work / f"{label}.log",
        ))

    before = almond("resolve-before", "project", "resolve", "--profile", "release-shared-ffi")
    preview = almond("preview", "project", "migrate", "preview", "--solution", "previous.sln")
    migration = almond("apply", "project", "migrate", "apply", preview["id"], "--solution", "previous.sln")
    assert (root / "almond.lua").is_file() and not (root / "almond.toml").exists()
    assert before == almond("resolve-after", "project", "resolve", "--profile", "release-shared-ffi")
    runners = {}
    backend = ("--backend", "bazel") if args.bazel else ("--offline",)
    for profile, target in (("debug", "cpp-probe"), ("release-shared-ffi", "c-probe")):
        built = almond(f"build-{profile}", "build", "--profile", profile, "--target", target, *backend, "--build-missing")
        ran = almond(f"run-{profile}", "build", "run", "--profile", profile, "--target", target, *backend)
        runners[profile] = {"build": built, "run": ran}
    lock = (root / "conan.lock").read_bytes()
    if args.bazel:
        prepared = almond("check-generated", "project", "generate", "--backend", "bazel", "--profile", "debug", "--check")
        assert prepared["ready"]
        configured = almond(
            "database", "build", "configure", "--backend", "bazel", "--profile", "release-shared-ffi",
            "--target", "//consumers:c-probe", "--database", "IDE/compile_commands.json",
        )
        assert configured["resolved_bazel_targets"][0]["label"] == "//consumers:c-probe"
        assert len(json.loads(Path(configured["compilation_database"]).read_bytes())) >= 3
        solutions = {}
        for solution_format in ("sln", "slnx"):
            export = ("ide", "generate", "visual-studio", "--backend", "bazel", "--solution-format",
                      solution_format, "--profile", "release-shared-ffi", "--target-query", "name=c-probe")
            solution = almond(f"solution-{solution_format}", *export)
            assert solution["selected_targets"] == ["c-probe"] and "math" in solution["project_files"]
            invocations = set((root / "build/almond/logs").iterdir())
            same = almond(f"solution-{solution_format}-unchanged", *export)
            assert same["cache"] == "inputs-match" and same["changed_outputs"] == 0
            assert set((root / "build/almond/logs").iterdir()) == invocations
            solutions[solution_format] = solution["solution"]
            assert GUID.strip("{}") in Path(solution["solution"]).read_text(encoding="utf-8-sig").upper()
            for action in ("Build", "Rebuild", "Clean"):
                call([args.msbuild.resolve(), solution["solution"], "-nologo", f"-target:{action}",
                      "-p:Configuration=release-shared-ffi", "-p:Platform=x64"],
                     root, ide_environment(env), work / f"msbuild-{solution_format}-{action.lower()}.log")
        bzlmod = (root / "MODULE.bazel.lock").read_bytes()
        solution = solutions
    else:
        solution = almond("solution", "ide", "generate", "visual-studio", "--solution-format", "sln", "--offline")
        projects = solution_projects(Path(solution["solution"]))
        assert projects["math"] == GUID
        for action in ("Build", "Rebuild", "Clean"):
            call([args.msbuild.resolve(), solution["solution"], "-nologo", f"-target:{action}",
                  "-p:Configuration=release-shared-ffi", "-p:Platform=x64"],
                 root, ide_environment(env), work / f"msbuild-{action.lower()}.log")
    rollback = almond("rollback", "project", "migrate", "rollback", preview["id"])
    assert (root / "almond.toml").read_bytes() == original and not (root / "almond.lua").exists()
    assert (root / "conan.lock").read_bytes() == lock
    if args.bazel:
        assert (root / "MODULE.bazel.lock").read_bytes() == bzlmod
    result = work / "contract.json"
    result.write_text(json.dumps({"migration": migration, "rollback": rollback,
                                 "profiles": runners, "solution": solution}, indent=2) + "\n",
                      encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--xmake", required=True, type=Path)
    parser.add_argument("--msbuild", required=True, type=Path)
    parser.add_argument("--bazel", type=Path)
    parser.add_argument("--conan", type=Path, default=ROOT / ".venv/Scripts/conan.exe")
    parser.add_argument("--almond", type=Path, default=ROOT / "target/debug/almond.exe")
    print(verify(parser.parse_args()))
