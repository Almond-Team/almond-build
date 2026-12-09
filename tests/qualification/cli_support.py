"""Shared helpers for Rust CLI qualification fixtures."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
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


def solution_projects(path):
    content = path.read_text(encoding="utf-8-sig")
    return {
        name: guid.upper()
        for name, guid in re.findall(
            r'^Project\("[^"]+"\) = "([^"]+)", "[^"]+\.vcxproj", "(\{[^"]+\})"', content, re.M | re.I
        )
    }
