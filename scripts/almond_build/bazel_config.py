"""Use the selected Windows host profile for Bazel C++ actions."""

import json
import os
import sys
from pathlib import Path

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
    compiler = selection["compiler"]
    platform = "//:msvc" if compiler == "msvc" else "//:clang_cl"
    environment = {
        "BAZEL_VC": str(Path(selection["linker_path"]).parents[6]),
        "BAZEL_VC_FULL_VERSION": selection["msvc_toolset"],
        "BAZEL_WINSDK_FULL_VERSION": selection["sdk_version"],
    }
    arguments = [
        f"--platforms={platform}",
        f"--platform_suffix={selection['key'].rsplit('-', 1)[-1]}",
        "--compilation_mode=" + ("dbg" if selection["build_type"] == "Debug" else "opt"),
        "--features=-default_cpp_std",
        f"--cxxopt={selection['compile_flags'][0]}",
        f"--copt=/{selection['crt']}",
        *(f"--linkopt={flag}" for flag in selection["link_flags"]),
    ]
    if selection["build_type"] in {"Debug", "RelWithDebInfo"}:
        arguments += ["--features=generate_pdb_file"]
    if selection["build_type"] == "RelWithDebInfo":
        arguments += ["--copt=/Z7"]
    if diagnostic := selection.get("diagnostic"):
        arguments.extend(f"--copt={flag}" for flag in diagnostic["compile_flags"])
        if diagnostic["runtime_dirs"]:
            environment["PATH"] = os.pathsep.join([*diagnostic["runtime_dirs"], os.environ.get("PATH", "")])
            arguments.append("--test_env=PATH")
    if compiler == "msvc":
        environment.update(
            ALMOND_BAZEL_PYTHON=sys.executable,
            ALMOND_BAZEL_MSVC_DRIVER=str(Path(__file__).with_name("msvc_bazel_driver.py")),
        )
    elif compiler == "clang-cl":
        environment["BAZEL_LLVM"] = str(Path(selection["compiler_path"]).parents[1])
        environment["ALMOND_BAZEL_CLANG_LINKER"] = selection["linker_path"]
        arguments += [
            f"--extra_execution_platforms={platform}",
            "--extra_toolchains=@local_config_cc//:cc-toolchain-x64_windows-clang-cl",
        ]
    return arguments, environment
