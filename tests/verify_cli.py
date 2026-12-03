"""Verify the Almond CLI on a separate project and Conan cache."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "almond-cli-fixture"


def call(command, directory, environment, log):
    result = subprocess.run(
        [str(argument) for argument in command],
        cwd=directory, env=environment, capture_output=True, encoding="utf-8", errors="replace", timeout=900,
    )
    log.write_text(result.stdout + result.stderr, encoding="utf-8")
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
    assert "conan.lock" in initial
    assert ("MODULE.bazel.lock" in initial) == (args.backend == "bazel")
    for version, value in (("1.0", 42), ("2.0", 43)):
        producer = write_package(work, version, value)
        call([*conan, "export", producer, "--no-remote"], project, conan_environment, logs / f"export-{version}.log")
    command("add", "deps", "add", f"{PACKAGE}/1.0", *offline)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True, help="Fresh isolated directory for the example")
    parser.add_argument("--backend", choices=("xmake", "bazel"), required=True)
    parser.add_argument("--cppstd", choices=(20, 23), type=int, default=20)
    parser.add_argument("--almond", type=Path, help="Installed CLI to verify instead of the source tree")
    parser.add_argument("--bazelrc", type=Path, help="Optional Bazel repository configuration for the fixture")
    parser.add_argument("--offline", action="store_true")
    verify(parser.parse_args())


if __name__ == "__main__":
    main()
