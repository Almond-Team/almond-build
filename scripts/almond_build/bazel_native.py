"""Build flags and environment for a prepared Bazel Windows toolchain."""

import os
from pathlib import Path


def bazel_flags(compiler, key, build_type, cpp_flag, crt, link_flags, diagnostic_flags=()):
    platform = "//:msvc" if compiler == "msvc" else "//:clang_cl"
    arguments = [
        f"--platforms={platform}",
        f"--platform_suffix={key.rsplit('-', 1)[-1]}",
        "--compilation_mode=" + ("dbg" if build_type == "Debug" else "opt"),
        "--features=-default_cpp_std",
        f"--cxxopt={cpp_flag}",
        f"--copt=/{crt}",
        *(f"--linkopt={flag}" for flag in link_flags),
        *(f"--copt={flag}" for flag in diagnostic_flags),
    ]
    if build_type in {"Debug", "RelWithDebInfo"}:
        arguments.append("--features=generate_pdb_file")
    if build_type == "RelWithDebInfo":
        arguments.append("--copt=/Z7")
    if compiler == "clang-cl":
        arguments += [
            f"--extra_execution_platforms={platform}",
            "--extra_toolchains=@local_config_cc//:cc-toolchain-x64_windows-clang-cl",
        ]
    return arguments


def bazel_environment(compiler, driver, linker, toolset, sdk, python, msvc_driver, runtime_dirs=()):
    environment = {
        "BAZEL_VC": str(Path(linker).parents[6]),
        "BAZEL_VC_FULL_VERSION": toolset,
        "BAZEL_WINSDK_FULL_VERSION": sdk,
    }
    if compiler == "msvc":
        environment.update(ALMOND_BAZEL_PYTHON=python, ALMOND_BAZEL_MSVC_DRIVER=str(msvc_driver))
    else:
        environment.update(BAZEL_LLVM=str(Path(driver).parents[1]), ALMOND_BAZEL_CLANG_LINKER=linker)
    if runtime_dirs:
        environment["PATH"] = os.pathsep.join([*runtime_dirs, os.environ.get("PATH", "")])
    return environment
