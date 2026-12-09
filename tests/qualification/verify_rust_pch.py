"""Qualify managed tests, benchmarks, Windows resources, and C++ PCH exclusions."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from xml.etree import ElementTree

from cli_support import ROOT, call


SOURCES = {
    "include/standard.hpp": "#pragma once\n#define ALMOND_PCH 40\n",
    "src/main.cpp": '''#include <windows.h>
#include <string_view>
#ifndef ALMOND_PCH
#error The test source needs the precompiled header.
#endif
int answer();
int main(int argc, char **argv) {
    return ALMOND_PCH + answer() != 42 || argc != 2 || std::string_view(argv[1]) != "with spaces" ||
           !FindResourceW(nullptr, MAKEINTRESOURCEW(100), MAKEINTRESOURCEW(10));
}
''',
    "src/unity-isolated.cpp": '''#ifdef ALMOND_PCH
#error The precompiled header must be excluded from this source.
#endif
int answer() { return 2; }
''',
    "src/fixture.rc": "100 RCDATA BEGIN 7 END\n",
    "bench.cpp": '#include <cstdio>\nint main() { std::puts("benchmark sample"); }\n',
    "types.natvis": '<AutoVisualizer xmlns="http://schemas.microsoft.com/vstudio/debugger/natvis/2010" />\n',
    "runtime.txt": "fixture runtime file\n",
}


def verify(args):
    work = args.work.resolve()
    root = work / "w"
    root.mkdir(parents=True, exist_ok=False)
    env = {**os.environ, "CONAN_HOME": str(work / "h"), "ALMOND_CONAN_PATH": str(args.conan.resolve()),
           "ALMOND_XMAKE_PATH": str(args.xmake.resolve()), "PYTHONUTF8": "1"}
    for name, source in SOURCES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    (root / "almond.lua").write_text(f'''
workspace "pch-workspace"
    backend "xmake"
    backends {{ "xmake", "bazel" }}
profile "debug"
    compiler "{args.compiler}"
profile "release"
    compiler "{args.compiler}"
project "fixture-test"
    kind "test"
    files {{ "src/*.cpp" }}
    pch {{ header = "include/standard.hpp", exclude = {{ "src/*-isolated.cpp" }} }}
    winresources {{ "src/*.rc" }}
    natvis {{ "types.natvis" }}
    resources {{ "runtime.txt" }}
    generatedfiles {{ "build/fixture/source.generated.hpp" }}
project "fixture-bench"
    kind "benchmark"
    files {{ "bench.cpp" }}
launch "fixture-launch"
    launch_target "fixture-test"
    arguments {{ "with spaces" }}
''', encoding="utf-8")

    def almond(label, *arguments):
        return json.loads(call([args.almond.resolve(), "--workspace", root, *arguments],
                               root, env, work / f"{label}.log"))

    rows = {}
    for profile in ("debug", "release"):
        tests = almond(f"test-{profile}", "test", "run", "--filter", "fixture-*", "--profile", profile, "--offline")
        assert tests["targets"] == ["fixture-test"] and len(tests["results"]) == 1
        assert tests["results"][0]["launch"] == "fixture-launch"
        rows[profile] = tests
    bench = almond("bench", "perf", "bench", "run", "--profile", "release", "--offline")
    assert bench["targets"] == ["fixture-bench"]
    assert "benchmark sample" in Path(bench["results"][0]["output"]["stdout"]).read_text(encoding="utf-8")
    generated = almond("ide", "ide", "generate", "visual-studio", "--profile", "debug", "--targets", "fixture-test",
                       "--launch", "fixture-launch", "--database", "compile_commands.json", "--offline")
    ns = {"m": "http://schemas.microsoft.com/developer/msbuild/2003"}
    projects = [ElementTree.parse(path) for path in (root / "build/rider/xmake/almond").rglob("*.vcxproj")]
    assert any("fixture.rc" in row.attrib["Include"] for project in projects for row in project.findall(".//m:ResourceCompile", ns))
    assert any("types.natvis" in row.attrib["Include"] for project in projects for row in project.findall(".//m:Natvis", ns))
    assert any("source.generated.hpp" in row.attrib["Include"] for project in projects for row in project.findall(".//m:ClInclude", ns))
    commands = json.loads((root / "compile_commands.json").read_bytes())
    main = next(row for row in commands if Path(row["file"]).name == "main.cpp")
    excluded = next(row for row in commands if Path(row["file"]).name == "unity-isolated.cpp")

    def command(row):
        return row["command"] if "command" in row else " ".join(row["arguments"])

    assert any(flag in command(main).lower() for flag in ("-yu", "/yu", "-include-pch")), main
    assert not any(flag in command(excluded).lower() for flag in ("-yu", "/yu", "-include-pch")), excluded
    unsupported = subprocess.run([args.almond.resolve(), "--workspace", root, "build", "configure",
                                  "--backend", "bazel", "--profile", "debug", "--offline"],
                                 cwd=root, env=env, capture_output=True, check=False)
    (work / "bazel-unsupported.log").write_bytes(unsupported.stdout + unsupported.stderr)
    assert unsupported.returncode == 1 and b'"fixture-test" requests a PCH' in unsupported.stderr
    assert not (root / "build/almond/bazel").exists()
    receipt = work / "contract.json"
    receipt.write_text(json.dumps({"profiles": rows, "benchmark": bench, "ide": generated, "pch": [main, excluded]},
                                  indent=2) + "\n", encoding="utf-8")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--xmake", required=True, type=Path)
    parser.add_argument("--compiler", choices=("msvc", "clang-cl"), default="msvc")
    parser.add_argument("--conan", type=Path, default=ROOT / ".venv/Scripts/conan.exe")
    parser.add_argument("--almond", type=Path, default=ROOT / "target/debug/almond.exe")
    print(verify(parser.parse_args()))
