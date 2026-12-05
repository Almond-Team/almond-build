"""Replay numerical candidates that use pinned upstream sources or binaries."""

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

from numerical_fixture import native_program, visual_studio_environment
from verify_blas import imported_dlls
from verify_windows import ROOT

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


SOURCE = ROOT / "examples/qualification/numerical-addons"
RELEASES = {
    "cppad": ("cppad-20260000.0.tar.gz", "CppAD-20260000.0",
              "41ec617bb1e4163da381aaa5083a152e033631e9b5e135ccdc3466aaa1dc9001"),
    "autodiff": ("autodiff-1.1.2.tar.gz", "autodiff-1.1.2",
                 "86f68aabdae1eed214bfbf0ddaa182c78ea1bb99e4df404efb7b94d30e06b744"),
    "ipopt": ("ipopt-3.14.19-md.zip", "Ipopt-3.14.19-win64-msvs2022-md",
              "bd7818a19c2a627f1dcd538358833fbcb17c35080e19b4228be3f66cadf8c8fd"),
    "blaspp": ("blaspp-2025.05.28.tar.gz", "blaspp-2025.05.28",
               "8a4254e672e7f422eb62f70861f70bfa9582b622ef9e448bec3b6639b8077f8c"),
    "lapackpp": ("lapackpp-2025.05.28.tar.gz", "lapackpp-2025.05.28",
                 "a29be08104f52ca835e300a6aa0530831d67c52a57f72e7b4fb36b3f6859ab7c"),
    "clapack": ("clapack-3.2.1-cmake.tgz", "clapack-3.2.1-CMAKE",
                "0b3f782bc24845d85f36bafbff0f2f1384dc72df730fda4e7924ec1a70baca5a"),
    "netlib": ("lapack-3.12.1.tar.gz", "lapack-3.12.1",
               "2ca6407a001a474d4d4d35f3a61550156050c48016d949f0da0529c0aa052422"),
}


def unpack(release, archives, work):
    name, directory, digest = RELEASES[release]
    archive = archives / name
    if artifact_sha256(archive) != digest:
        raise SetupError(f"Unexpected digest for {archive}.")
    destination = work / "source"
    destination.mkdir(parents=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as distribution:
            distribution.extractall(destination)
    else:
        with tarfile.open(archive) as distribution:
            distribution.extractall(destination, filter="data")
    return destination / directory, {"archive": name, "sha256": digest}


def cmake_install(windows, selected, source, work, options, target=None, tool_dirs=()):
    cmake = shutil.which("cmake.exe")
    if not cmake:
        raise SetupError("CMake is required for the pinned upstream recipe.")
    env = visual_studio_environment(windows, selected)
    if tool_dirs:
        env["PATH"] = os.pathsep.join([*(str(directory) for directory in tool_dirs), env["PATH"]])
    ninja = (Path(windows["msvc"]["installation"]) / "Common7/IDE/CommonExtensions/Microsoft"
             / "CMake/Ninja/ninja.exe")
    build = work / "build"
    prefix = work / "sdk"
    command = [cmake, "-S", source, "-B", build, "-G", "Ninja", f"-DCMAKE_MAKE_PROGRAM={ninja}",
               f"-DCMAKE_C_COMPILER={selected['compiler_path']}", f"-DCMAKE_CXX_COMPILER={selected['compiler_path']}",
               "-DCMAKE_BUILD_TYPE=Release", f"-DCMAKE_INSTALL_PREFIX={prefix}", *options]
    run_logged(command, work / "configure.log", cwd=work, env=env)
    run_logged([cmake, "--build", build, "--parallel", 3, *(("--target", target) if target else ())],
               work / "build.log", cwd=work, env=env, timeout=3600)
    run_logged([cmake, "--install", build], work / "install.log", cwd=work, env=env)
    return prefix


def run_native(windows, selected, case, work, *, includes, link=(), runtime=(), defines=()):
    exe, env = native_program(windows, selected, [SOURCE / f"{case}.cpp"], work,
                              cc_flags=[*(f"/I{include}" for include in includes), *defines],
                              link_flags=link, runtime=runtime)
    output = run_logged([exe], work / "run.log", cwd=work, env=env).stdout.strip()
    llvm = Path(windows["clang_cl"]["path"]).parent
    return {"output": output, "imports": sorted(imported_dlls(llvm, exe, work / "imports.log"))}


def ipopt(windows, selected, args):
    sdk, origin = unpack("ipopt", args.archives, args.work)
    llvm = Path(windows["clang_cl"]["path"]).parent
    runtime = sorted(imported_dlls(llvm, sdk / "bin/ipopt-3.dll", args.work / "solver-imports.log"))
    if not any("mumps" in dll.lower() for dll in runtime):
        raise SetupError("The chosen Ipopt binary does not import the MUMPS solver.")
    solved = run_native(windows, selected, "ipopt", args.work / "run", includes=[sdk / "include"],
                        link=[sdk / "lib/ipopt.dll.lib"], runtime=[sdk / "bin"])
    return {**origin, "linear_solver": "MUMPS", "solver_imports": runtime, "result": solved}


def differentiation(windows, selected, args):
    work = args.work
    source, origin = unpack("cppad", args.archives, work / "cppad")
    options = [f"-Dcppad_prefix={work / 'cppad/sdk'}", "-Dcppad_static_lib=TRUE"]
    if args.pkg_config:
        options.append(f"-DPKG_CONFIG_EXECUTABLE={args.pkg_config.resolve()}")
    prefix = cmake_install(windows, selected, source, work / "cppad", options, target="cppad_lib")
    libraries = list((prefix / "lib").glob("*cppad_lib*.lib"))
    if len(libraries) != 1:
        raise SetupError(f"Expected one built CppAD archive in {prefix}.")
    tape = run_native(windows, selected, "cppad", work / "cppad/run", includes=[prefix / "include"],
                      link=libraries, runtime=[prefix / "bin"])
    source, other = unpack("autodiff", args.archives, work / "autodiff")
    forward = run_native(windows, selected, "autodiff", work / "autodiff/run", includes=[source])
    return {"cppad": {**origin, **tape, "type": "CppAD::AD<double>"},
            "autodiff": {**other, **forward, "type": "autodiff::dual"}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--archives", type=Path, default=ROOT / "build/q/sources14")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--case", choices=("ipopt", "ad"), required=True)
    parser.add_argument("--pkg-config", type=Path, help="Local pkgconf used by the CppAD CMake recipe")
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.archives = args.archives.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        selected = configuration(windows, "msvc", 20, "release", None)
        scenario = ipopt if args.case == "ipopt" else differentiation
        outcome = scenario(windows, selected, args)
        write_json(args.work / "sources.json", {"configuration": selected, "case": args.case, "result": outcome})
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-numerical-sources: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
