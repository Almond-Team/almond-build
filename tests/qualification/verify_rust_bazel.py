"""Verify the Rust CLI's native Bazel route with a Conan component and Windows winsock."""

import argparse
import json
import os
from pathlib import Path
from xml.etree import ElementTree

from verify_cli import ROOT, call
from verify_cli_migration import solution_projects
from verify_rust_managed import APP, ARGUMENTS, export_recipes, ide_environment


MODULE = '''
module(name = "almond_rust_bazel_fixture")
bazel_dep(name = "rules_cc", version = "0.2.25")
bazel_dep(name = "platforms", version = "1.1.0")
cc_configure = use_extension("@rules_cc//cc:extensions.bzl", "cc_configure_extension")
use_repo(cc_configure, "local_config_cc")
fixture = use_extension("//:fixture.bzl", "fixture")
use_repo(fixture, "fixture")
'''

BUILD = '''
load("@rules_cc//cc:cc_binary.bzl", "cc_binary")
load("@rules_cc//cc:cc_library.bzl", "cc_library")
load("@rules_cc//cc:cc_test.bzl", "cc_test")

platform(
    name = "msvc",
    constraint_values = [
        "@platforms//cpu:x86_64", "@platforms//os:windows",
        "@rules_cc//cc/private/toolchain:msvc",
    ],
)

platform(
    name = "clang_cl",
    constraint_values = [
        "@platforms//cpu:x86_64", "@platforms//os:windows",
        "@rules_cc//cc/private/toolchain:clang-cl",
    ],
)

genrule(
    name = "generated-header",
    outs = ["generated.hpp"],
    cmd_bat = "echo #define ALMOND_GENERATED 42 > $@",
)

cc_library(
    name = "core",
    hdrs = [":generated-header"],
    deps = ["@fixture//:api"],
)

cc_binary(
    name = "probe",
    srcs = ["main.cpp"],
    deps = [":core"],
    data = ["runtime.txt"],
    linkopts = ["ws2_32.lib"],
)

cc_test(
    name = "probe-test",
    srcs = ["test.cpp"],
    deps = [":core"],
)
'''

EXTENSION = '''
def _repository(ctx):
    packages = json.decode(ctx.read(ctx.getenv("ALMOND_BAZEL_PACKAGES")))
    folder = ctx.path(packages["almond-cli-fixture"]["package_folder"])
    ctx.symlink(folder.get_child("include"), "include")
    ctx.file("BUILD.bazel", """
load("@rules_cc//cc:cc_library.bzl", "cc_library")
cc_library(name = "api", hdrs = glob(["include/*.hpp"]), includes = ["include"], visibility = ["//visibility:public"])
""")

_conan_api = repository_rule(implementation = _repository)

def _extension(ctx):
    _conan_api(name = "fixture")

fixture = module_extension(implementation = _extension)
'''

RECIPE = '''
from conan import ConanFile


class Fixture(ConanFile):
    name = "native-bazel-fixture"
    version = "0.1.0"
    settings = "os", "arch", "compiler", "build_type"
    python_requires = "almond-build/0.1.0"
    requires = ("almond-cli-fixture/1.0",)

    def build_requirements(self):
        self.tool_requires("almond-cli-generator/1.0")

    def generate(self):
        self.python_requires["almond-build"].module.AlmondBazelDeps(self).generate()
'''


def verify(args):
    work = args.work.resolve()
    root = work / "w"
    root.mkdir(parents=True, exist_ok=False)
    lua = (
        'workspace "native-bazel-fixture"\n    native()\n    backend "bazel"\n'
        f'profile "debug"\n    compiler "{args.compiler}"\n'
        f'profile "release"\n    compiler "{args.compiler}"\n    cppstd(23)\n'
    )
    sources = {"almond.lua": lua, "BUILD.bazel": BUILD, "MODULE.bazel": MODULE,
               "fixture.bzl": EXTENSION, "conanfile.py": RECIPE, "runtime.txt": "fixture runfiles\n",
               "test.cpp": '#include "generated.hpp"\nint main() { return ALMOND_GENERATED != 42; }\n',
               "main.cpp": APP.replace('"core/api.hpp"', '"almond_cli_fixture.hpp"\n#include "generated.hpp"\n'
                                       'static_assert(ALMOND_GENERATED == 42);')}
    for name, source in sources.items():
        (root / name).write_text(source, encoding="utf-8")
    conan = args.conan.resolve()
    env = {**os.environ, "CONAN_HOME": str(work / "h"), "ALMOND_CONAN_PATH": str(conan),
           "ALMOND_BAZEL_OUTPUT_ROOT": str(work / "bazel-cache"), "PYTHONUTF8": "1"}
    export_recipes(work, root, conan, env)

    def almond(label, *arguments):
        return json.loads(call(
            [args.almond.resolve(), "--workspace", root, "--bazel-path", args.bazel.resolve(), *arguments],
            root, env, work / f"{label}.log",
        ))

    built = almond("build", "build", "--profile", "debug", "--target", "//:probe", "--build-missing")
    assert (root / "MODULE.bazel.lock").is_file()
    locks = {(root / lock): (root / lock).read_bytes() for lock in ("conan.lock", "MODULE.bazel.lock")}
    configured = almond("configure", "build", "configure", "--profile", "debug", "--target", "//:probe",
                        "--database", "Bazel export/compile_commands.json")
    target, = configured["resolved_bazel_targets"]
    assert target["label"] == "//:probe" and target["rule_class"] == "cc_binary" and target["configuration"]
    assert "cc_binary rule //:probe" in Path(configured["output"]["stdout"]).read_text(encoding="utf-8")
    commands = json.loads(Path(configured["compilation_database"]).read_text(encoding="utf-8"))
    assert len(commands) == 1 and Path(commands[0]["file"]).name == "main.cpp"
    assert Path(commands[0]["directory"]).is_absolute() and "/std:c++20" in commands[0]["arguments"]
    launched = almond("run", "build", "run", "--profile", "debug", "--target", "//:probe", "--", *ARGUMENTS)
    assert "almond fixture argv verified" in Path(launched["output"]["stdout"]).read_text(encoding="utf-8")
    assert launched["conan"]["reused"]
    release = almond("release", "build", "--profile", "release", "--target", "//:probe", "--build-missing")
    tests = almond("tests", "test", "run", "--profile", "release", "--filter", "//:probe-test")
    assert tests["targets"] == ["//:probe-test"] and tests["results"][0]["output"]["exit_code"] == 0
    dependencies = almond("dependencies", "deps", "why", "ws2_32", "--profile", "debug", "--view", "json")
    assert dependencies["target_source"] == "bazel-configured" and dependencies["paths"]
    solutions = {}
    if args.msbuild:
        for fmt in ("sln", "slnx"):
            exported = almond(f"export-{fmt}", "ide", "generate", "visual-studio", "--solution-format", fmt,
                              "--targets", "//:probe")
            solution = Path(exported["solution"])
            if fmt == "sln":
                assert {"//:probe", "//:core"} <= solution_projects(solution).keys()
            else:
                assert all(name in solution.read_text(encoding="utf-8-sig") for name in ("//:probe", "//:core"))
            projects = list((root / "build/rider/bazel/almond").rglob("*.vcxproj"))
            props = list((root / "build/rider/bazel/almond").rglob("*.props"))
            core = Path(exported["project_files"]["//:core"])
            for file in (core, core.with_suffix(".vcxproj.filters")):
                headers = ElementTree.parse(file).findall(".//{*}ClInclude")
                generated, = [node.get("Include") for node in headers
                              if Path(node.get("Include")).name == "generated.hpp"]
                assert "debug" in Path(generated).parts
            assert any("runtime.txt" in project.read_text(encoding="utf-8-sig") for project in projects)
            assert any("RUNFILES_MANIFEST_FILE" in file.read_text(encoding="utf-8-sig") for file in props)
            for action in ("Build", "Rebuild", "Clean"):
                call([args.msbuild.resolve(), solution, "-nologo", f"-target:{action}",
                      "-p:Configuration=debug", "-p:Platform=x64"], root, ide_environment(env),
                     work / f"msbuild-{fmt}-{action.lower()}.log")
            solutions[fmt] = exported
    assert all(path.read_bytes() == data for path, data in locks.items())
    assert all((root / name).read_text(encoding="utf-8") == source for name, source in sources.items())
    receipt = work / "contract.json"
    receipt.write_text(json.dumps({args.compiler: {
        "build": built, "configured": configured, "run": launched, "release": release,
        "dependencies": dependencies, "solutions": solutions, "tests": tests,
    }}, indent=2) + "\n", encoding="utf-8")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--bazel", required=True, type=Path)
    parser.add_argument("--msbuild", type=Path)
    parser.add_argument("--almond", type=Path, default=ROOT / "target/debug/almond.exe")
    parser.add_argument("--conan", type=Path, default=ROOT / ".venv/Scripts/conan.exe")
    parser.add_argument("--compiler", choices=("msvc", "clang-cl"), default="msvc")
    print(verify(parser.parse_args()))
