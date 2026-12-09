"""Verify packages produced by the Rust CLI with native Windows toolchains."""

import argparse
import json
import os
from pathlib import Path

from cli_support import ROOT, call


HOOK = '''
def publish(context):
    source, = context["inputs"]
    output = context["output"]
    (output / "manifest.txt").write_text(source.read_text() + context["profile"], encoding="utf-8")
    (output / "scratch.txt").write_text("private scratch", encoding="utf-8")
'''

CONSUMER = '''
from conan import ConanFile
from conan.tools.cmake import CMake, CMakeDeps, CMakeToolchain, cmake_layout
from conan.tools.build import can_run

class Consumer(ConanFile):
    settings = "os", "arch", "build_type", "compiler"
    test_type = "explicit"

    def requirements(self):
        self.requires(self.tested_reference_str)

    def layout(self):
        cmake_layout(self)

    def generate(self):
        CMakeDeps(self).generate()
        CMakeToolchain(self, generator="Ninja").generate()

    def build(self):
        cmake = CMake(self)
        cmake.configure()
        cmake.build()

    def test(self):
        if can_run(self):
            self.run("consumer.exe", env="conanrun")
'''


def verify(args):
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    home = work / "h"
    conan = args.conan.resolve()
    environment = {**os.environ, "CONAN_HOME": str(home), "ALMOND_CONAN_PATH": str(conan),
                   "ALMOND_XMAKE_PATH": str(args.xmake.resolve()), "PYTHONUTF8": "1"}
    if args.bazel:
        environment.update(ALMOND_BAZEL_PATH=str(args.bazel.resolve()),
                           ALMOND_BAZEL_OUTPUT_ROOT=str(work / "bazel-cache"))

    def almond(directory, log, *arguments):
        return json.loads(call([args.almond.resolve(), "--workspace", directory, *arguments],
                               directory, environment, work / f"{log}.log"))

    receipts = {}
    matrix = [("xmake", False, "debug"), ("xmake", True, "release")]
    if args.bazel:
        matrix.append(("bazel", False, "debug"))
    for backend, native, profile in matrix:
        mode = "native" if native else "managed"
        case = f"{backend}-{mode}"
        package = f"package-{case}"
        directory = work / case
        directory.mkdir()
        almond(directory, f"{case}-init", "project", "init", "--kind", "library",
               "--backend", backend, "--name", package, "--native" if native else "--managed")
        repeated = almond(directory, f"{case}-repeat", "project", "init", "--kind", "library",
                          "--backend", backend, "--name", package, "--native" if native else "--managed")
        assert repeated["created"] == []
        if native:
            manifest = directory / "almond.lua"
            manifest.write_text(manifest.read_text(encoding="utf-8").replace(
                'profile "release"\n', 'profile "release"\n    compiler "clang-cl"\n    cppstd(23)\n'),
                encoding="utf-8")
            recipe = directory / "conanfile.py"
            recipe.write_text(recipe.read_text(encoding="utf-8").replace(
                "    def build(self):\n",
                "    def build(self):\n"
                "        import subprocess\n"
                "        import sys\n"
                "        subprocess.run([sys.executable, '-c', \"print('native build output')\"], check=True)\n",
                1), encoding="utf-8")
        else:
            add_managed_inputs(directory, package, backend)
        offline = ("--offline",) if backend == "xmake" else ()
        receipt = almond(directory, f"{case}-package", "package", "create", "--profile", profile, *offline)
        graph = json.loads(Path(receipt["graph"]).read_text(encoding="utf-8"))
        if native:
            assert "native build output" in Path(receipt["output"]["stdout"]).read_text(encoding="utf-8")
        row, = (node for node in graph["graph"]["nodes"].values() if node["name"] == package)
        installed = Path(row["package_folder"])
        assert (installed / "include/library.hpp").is_file()
        assert (installed / f"lib/{package}.lib").is_file()
        assert all((Path(receipt["directory"]) / name).is_file() for name in ("host.profile", "build.profile"))
        if not native:
            output = installed / "res/almond/notes"
            assert (output / "manifest.txt").read_text(encoding="utf-8") == "qualification:debug"
            assert not (output / "scratch.txt").exists()
        if backend == "bazel":
            assert (installed / "bin/ffi.dll").is_file()
            assert (installed / "lib/ffi.lib").is_file()
            assert (directory / "MODULE.bazel.lock").is_file()
        if not native and backend == "xmake":
            consumer = create_consumer(directory, package)
            verified = almond(directory, f"{case}-verify", "package", "verify", "--profile", profile,
                              "--consumer", consumer, "--offline")
            assert verified["tested"] == receipt["reference"]
            output = "\n".join(Path(verified["output"][stream]).read_text(encoding="utf-8")
                               for stream in ("stdout", "stderr"))
            assert "conan package verified" in output
        bundle = almond(directory, f"{case}-bundle", "package", "bundle", "--profile", profile, "--offline")
        delivery = Path(bundle["release"])
        manifest = json.loads((delivery / "manifest.json").read_text(encoding="utf-8"))
        bom = json.loads((delivery / "sbom.json").read_text(encoding="utf-8"))
        assert manifest["reference"] == receipt["reference"]
        assert bom["metadata"]["component"]["name"] == package
        assert (delivery / "packages.tgz").is_file()
        if backend == "bazel":
            assert (delivery / "MODULE.bazel.lock").read_bytes() == (directory / "MODULE.bazel.lock").read_bytes()
            assert (delivery / "runtime/ffi.dll").is_file()
        replay_consumer = directory / "replay-consumer"
        replay_consumer.mkdir()
        (replay_consumer / "conanfile.txt").write_text(f"[requires]\n{package}/0.1.0\n", encoding="utf-8")
        replay = almond(directory, f"{case}-replay", "package", "replay", "--profile", profile,
                        "--consumer", replay_consumer, "--offline")
        assert replay["verified"] and replay["reference"] == receipt["reference"]
        receipts[case] = {**receipt, "bundle": bundle, "replay": replay}
    result = work / "contract.json"
    result.write_text(json.dumps(receipts, indent=2) + "\n", encoding="utf-8")
    return result


def add_managed_inputs(directory, package, backend):
    manifest = directory / "almond.lua"
    source = manifest.read_text(encoding="utf-8")
    source += (
        f'\nextension("notes", {{ backend = "conan", path = "notes.py", symbol = "publish", '
        f'targets = {{ "{package}" }}, inputs = {{ "notes.txt" }}, outputs = {{ "manifest.txt" }} }})\n'
    )
    (directory / "notes.py").write_text(HOOK, encoding="utf-8")
    (directory / "notes.txt").write_text("qualification:", encoding="utf-8")
    if backend == "bazel":
        source = source.replace(f'components = {{ "{package}" }}', f'components = {{ "{package}", "ffi" }}')
        source += '\nproject "ffi"\n    kind "shared"\n    files { "src/ffi.cpp" }\n'
        (directory / "src/ffi.cpp").write_text(
            'extern "C" __declspec(dllexport) int fixture() { return 7; }\n', encoding="utf-8")
    manifest.write_text(source, encoding="utf-8")


def create_consumer(directory, package):
    name = "test-consumer"
    root = directory / name
    root.mkdir()
    (root / "conanfile.py").write_text(CONSUMER, encoding="utf-8")
    (root / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.20)\nproject(PackageConsumer LANGUAGES CXX)\n"
        f"find_package({package} CONFIG REQUIRED)\n"
        "add_executable(consumer main.cpp)\n"
        f"target_link_libraries(consumer PRIVATE {package}::{package})\n",
        encoding="utf-8")
    (root / "main.cpp").write_text(
        '#include <cstdio>\n#include "library.hpp"\n'
        'int main() { if (almond_library_version() != 1) return 1; puts("conan package verified"); }\n',
        encoding="utf-8")
    return name


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--almond", type=Path, default=ROOT / "target/debug/almond.exe")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--conan", type=Path, required=True)
    parser.add_argument("--xmake", type=Path, required=True)
    parser.add_argument("--bazel", type=Path)
    print(verify(parser.parse_args()))
