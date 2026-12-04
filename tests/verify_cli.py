"""Verify the Almond CLI on a separate project and Conan cache."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "almond-cli-fixture"


def call(command, directory, environment, log, *, expect_failure=False):
    result = subprocess.run(
        [str(argument) for argument in command],
        cwd=directory, env=environment, capture_output=True, encoding="utf-8", errors="replace", timeout=900,
    )
    log.write_text(result.stdout + result.stderr, encoding="utf-8")
    if expect_failure:
        assert result.returncode, f"Expected a failure. Log: {log}"
        return result.stderr
    if result.returncode:
        raise RuntimeError(f"{command[0]} exited with {result.returncode}. Log: {log}\n{result.stderr[-3000:]}")
    return result.stdout


def write_package(work, version, result):
    source = work / f"producer-{version}"
    include = source / "include"
    include.mkdir(parents=True)
    (include / "almond_cli_fixture.hpp").write_text(
        f"#pragma once\nconstexpr int almond_cli_fixture() {{ return {result}; }}\n", encoding="utf-8",
    )
    (source / "conanfile.py").write_text(
        "from conan import ConanFile\n"
        "from conan.tools.files import copy\n"
        "from pathlib import Path\n\n"
        "class Example(ConanFile):\n"
        f"    name = {PACKAGE!r}\n"
        f"    version = {version!r}\n"
        "    package_type = 'header-library'\n"
        "    exports_sources = 'include/*'\n\n"
        "    def package(self):\n"
        "        copy(self, '*.hpp', str(Path(self.source_folder) / 'include'),\n"
        "             str(Path(self.package_folder) / 'include'))\n",
        encoding="utf-8",
    )
    return source


def snapshot(project):
    names = ("conan.lock", "MODULE.bazel.lock")
    return {name: hashlib.sha256((project / name).read_bytes()).hexdigest()
            for name in names if (project / name).is_file()}


def verify(args):
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    project = work / "consumer"
    project.mkdir()
    logs = work / "logs"
    logs.mkdir()
    if args.bazelrc:
        shutil.copyfile(args.bazelrc, project / ".bazelrc")
    environment = {**os.environ, "PYTHONUTF8": "1"}
    if args.almond:
        cli = [args.almond.resolve()]
    else:
        cli = [sys.executable, "-B", "-m", "almond_build.cli"]
        environment["PYTHONPATH"] = str(ROOT / "scripts")
    cli += ["--workspace", project]
    conan = [sys.executable, "-B", "-c", "from conan.cli.cli import main; import sys; sys.exit(main(sys.argv[1:]))"]
    conan_environment = {**environment, "CONAN_HOME": str(project / "build/conan-home")}
    offline = ["--offline"] if args.offline else []

    def command(label, *arguments):
        return call([*cli, *arguments], project, environment, logs / f"{label}.log")

    command("init", "project", "init", "--backend", args.backend, "--cppstd", str(args.cppstd), "--kind", "app",
            *offline)
    initial = snapshot(project)
    configuration = tomllib.loads((project / "almond.toml").read_text(encoding="utf-8"))
    assert configuration["schema"] == 2 and configuration["project"]["cppstd"] == args.cppstd
    assert set(configuration["profiles"]) == {"debug", "release", "release-debug-info"}
    assert all("mode" not in profile for profile in configuration["profiles"].values())
    assert "conan.lock" in initial
    assert ("MODULE.bazel.lock" in initial) == (args.backend == "bazel")
    for version, value in (("1.0", 42), ("2.0", 43)):
        producer = write_package(work, version, value)
        call([*conan, "export", producer, "--no-remote"], project, conan_environment, logs / f"export-{version}.log")
    command("add", "deps", "add", f"{PACKAGE}/1.0", "--target", "consumer", *offline)
    command("bind-smoke", "deps", "add", f"{PACKAGE}/1.0", "--target", "consumer-smoke", *offline)
    first = snapshot(project)
    assert first["conan.lock"] != initial["conan.lock"]
    source = project / "src/main.cpp"
    source.write_text('#include "almond_cli_fixture.hpp"\nint main() { return almond_cli_fixture() != 42; }\n',
                      encoding="utf-8")
    command("build", "build", "project", "--build-missing", *offline)
    command("test", "test", "run", *offline)
    assert snapshot(project) == first

    candidate = json.loads(command("review", "deps", "update", PACKAGE, "--to", f"{PACKAGE}/2.0",
                                   "--preview", *offline))
    assert candidate["status"] == "candidate" and snapshot(project) == first
    command("apply", "deps", "lock", "apply", candidate["id"])
    second = snapshot(project)
    assert second["conan.lock"] != first["conan.lock"]
    source.write_text('#include "almond_cli_fixture.hpp"\nint main() { return almond_cli_fixture() != 43; }\n',
                      encoding="utf-8")
    command("rebuild", "build", "project", "--build-missing", *offline)
    command("retest", "test", "run", *offline)
    assert snapshot(project) == second
    print(f"{args.backend} C++{args.cppstd}: verified init, add, build, test and reviewed update in {project}")


def verify_initialization(args):
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    environment = {**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": str(ROOT / "scripts")}
    cli = [args.almond.resolve()] if args.almond else [sys.executable, "-B", "-m", "almond_build.cli"]
    offline = ["--offline"] if args.offline else []

    def init(name, *arguments, expect_failure=False):
        return call([*cli, "--workspace", work, "project", "init", name, *arguments, *offline],
                    work, environment, work / f"{name}.log", expect_failure=expect_failure)

    for name, mode, kind, backend, extra in (
        ("default-app", (), "app", args.backend, ()),
        ("native-library", ("--native",), "library", args.backend, ()),
        ("managed-library", ("--managed",), "library", "xmake", ("--also-backend", "bazel")),
    ):
        root = work / name
        if args.bazelrc:
            root.mkdir()
            shutil.copyfile(args.bazelrc, root / ".bazelrc")
        init(name, "--kind", kind, "--backend", backend, "--cppstd", str(args.cppstd), *mode, *extra)
        document = tomllib.loads((root / "almond.toml").read_text(encoding="utf-8"))
        managed = mode != ("--native",)
        assert document.get("schema") == (2 if managed else None)
        assert document["project"]["cppstd"] == args.cppstd
        assert (root / ".almond/generated.json").is_file() == managed
        assert (root / "conanfile.py").is_file() and (root / "conan.lock").is_file()
        assert (root / "MODULE.bazel.lock").is_file() == (backend == "bazel" or bool(extra))
        assert (root / "xmake.lua").is_file() == (backend == "xmake")
        if kind == "library":
            assert (root / f"include/{name}.hpp").is_file()
    for name, flags in (("double-mode", ("--native", "--managed")),
                        ("native-extra", ("--native", "--also-backend", "bazel"))):
        init(name, *flags, expect_failure=True)
        assert not (work / name).exists()
    print(f"Verified initialization modes, templates and first locks in {work}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True, help="Fresh isolated directory for the example")
    parser.add_argument("--backend", choices=("xmake", "bazel"), required=True)
    parser.add_argument("--cppstd", choices=(20, 23), type=int, default=20)
    parser.add_argument("--almond", type=Path, help="Installed CLI to verify instead of the source tree")
    parser.add_argument("--bazelrc", type=Path, help="Optional Bazel repository configuration for the fixture")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--init-only", action="store_true", help="Verify initialization modes and their first locks")
    args = parser.parse_args()
    (verify_initialization if args.init_only else verify)(args)


if __name__ == "__main__":
    main()
