"""Use the selected Windows host profile for Bazel C++ actions."""

import json
import sys
from pathlib import Path

from .bazel_native import bazel_environment, bazel_flags
from .windows import SetupError


def check_conan_configuration(selection, directory):
    receipt = directory / "almond-bazel.json"
    hint = (
        f"Run conan install with the host/build profiles for {selection['key']} "
        f"and generate BazelDeps in {directory}."
    )
    if not receipt.is_file():
        raise SetupError(f"Missing Conan metadata {receipt}. {hint}")
    actual = json.loads(receipt.read_text(encoding="utf-8"))
    expected = {
        "arch": "x64",
        "platform": "windows",
        "toolchain": selection["compiler"],
        "mode": {"Debug": "debug", "RelWithDebInfo": "releasedbg", "Release": "release"}[selection["build_type"]],
        "crt": selection["crt"],
        "language": f"c++{selection['cppstd']}",
        "sdk": selection["sdk_version"],
        "toolset": selection["msvc_toolset"],
        "compiler_build": selection["compiler_build"],
        "stl_update": selection["stl_update"],
        "driver": Path(selection["compiler_path"]).as_posix(),
        "linker": Path(selection["linker_path"]).as_posix(),
        "instrumentation": selection.get("instrumentation"),
    }
    if diagnostic := selection.get("diagnostic"):
        expected["diagnostic_flags"] = {
            "cflags": diagnostic["compile_flags"], "cxxflags": diagnostic["compile_flags"],
            "exelinkflags": diagnostic["link_flags"], "sharedlinkflags": diagnostic["link_flags"],
        }
        expected["runtime_dirs"] = diagnostic["runtime_dirs"]
    different = [f"{name}: requested {value}, Conan has {actual.get(name)}"
                 for name, value in expected.items() if str(actual.get(name)) != str(value)]
    if different:
        raise SetupError(f"Conan/Bazel configuration mismatch for {selection['key']}: "
                         + "; ".join(different) + ". " + hint)


def bazel_settings(selection):
    diagnostic = selection.get("diagnostic", {})
    runtime = diagnostic.get("runtime_dirs", ())
    environment = bazel_environment(
        selection["compiler"], selection["compiler_path"], selection["linker_path"], selection["msvc_toolset"],
        selection["sdk_version"], sys.executable, Path(__file__).with_name("msvc_bazel_driver.py"), runtime,
    )
    arguments = bazel_flags(
        selection["compiler"], selection["key"], selection["build_type"], selection["compile_flags"][0],
        selection["crt"], selection["link_flags"], diagnostic.get("compile_flags", ()),
    )
    if runtime:
        arguments.append("--test_env=PATH")
    return arguments, environment
