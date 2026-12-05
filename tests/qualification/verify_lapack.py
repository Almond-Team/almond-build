"""Verify Netlib and CLAPACK, or the modern BLAS++ and LAPACK++ wrappers."""

import argparse
import re
import subprocess
import sys
from pathlib import Path

from numerical_fixture import native_program
from verify_blas import imported_dlls
from verify_numerical_sources import SOURCE, cmake_install, run_native, unpack
from verify_vendor_blas import blis_inputs, onemkl_inputs
from verify_windows import ROOT

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


def only_file(parent, pattern):
    files = sorted(parent.rglob(pattern))
    if len(files) != 1:
        raise SetupError(f"Expected exactly one {pattern} under {parent}. Found {len(files)}.")
    return files[0]


def import_library(windows, binary, work):
    llvm = Path(windows["clang_cl"]["path"]).parent
    reader = run_logged([llvm / "llvm-readobj.exe", "--coff-exports", binary], work / "exports.log").stdout
    names = re.findall(r"^\s*Name:\s*(\w+)\s*$", reader, re.M)
    if "LAPACKE_dgesv" not in names:
        raise SetupError("The reference LAPACK DLL does not export the LAPACKE_dgesv C interface.")
    definition = work / "lapacke.def"
    definition.write_text(f"LIBRARY {binary.name}\nEXPORTS\n" + "\n".join(sorted(set(names))) + "\n",
                          encoding="ascii")
    library = work / "lapacke.lib"
    archiver = Path(windows["msvc"]["path"]).with_name("lib.exe")
    run_logged([archiver, "/NOLOGO", "/MACHINE:X64", f"/DEF:{definition}", f"/OUT:{library}"],
               work / "import-lib.log")
    return library


def netlib(windows, selected, args):
    if not args.blis_root or not args.mingw_root:
        raise SetupError("This Netlib partner scenario requires --blis-root and --mingw-root.")
    work = args.work
    source, origin = unpack("netlib", args.archives, work)
    _, blas, blis_dll, _ = blis_inputs(args.blis_root.resolve())
    mingw = args.mingw_root.resolve() / "bin"
    gcc = mingw / "gcc.exe"
    fortran = mingw / "gfortran.exe"
    if not gcc.is_file() or not fortran.is_file():
        raise SetupError(f"Missing GCC and GFortran in {mingw}.")
    prefix = cmake_install(windows, selected, source, work, [
        f"-DCMAKE_C_COMPILER={gcc}", f"-DCMAKE_Fortran_COMPILER={fortran}", "-DBUILD_TESTING=OFF",
        "-DBUILD_SHARED_LIBS=ON", "-DLAPACKE=ON", "-DUSE_OPTIMIZED_BLAS=ON",
        f"-DBLAS_LIBRARIES={blas[0].as_posix()}", "-DBUILD_SINGLE=OFF", "-DBUILD_COMPLEX=OFF", "-DBUILD_COMPLEX16=OFF",
        "-DBUILD_DOUBLE=ON", "-DLAPACKE_BUILD_SINGLE=OFF", "-DLAPACKE_BUILD_COMPLEX=OFF",
        "-DLAPACKE_BUILD_COMPLEX16=OFF", "-DBUILD_INDEX64_EXT_API=OFF",
    ], tool_dirs=(mingw,))
    lapacke = only_file(prefix, "*lapacke*.dll")
    lapack = only_file(prefix, "*lapack.dll")
    library = import_library(windows, lapacke, work)
    llvm = Path(windows["clang_cl"]["path"]).parent
    imports = sorted(imported_dlls(llvm, lapack, work / "lapack-imports.log"))
    if blis_dll[0].name.lower() not in {name.lower() for name in imports}:
        raise SetupError("The built Reference LAPACK does not import the selected BLIS DLL.")
    result = run_native(windows, selected, "lapack_compat", work / "run", includes=[prefix / "include"],
                        defines=["/DHAVE_LAPACK_CONFIG_H", "/DLAPACK_COMPLEX_STRUCTURE"],
                        link=[library], runtime=[lapacke.parent, lapack.parent, blis_dll[0].parent, mingw])
    return {**origin, "blas": str(blas[0]), "blas_sha256": artifact_sha256(blas[0]),
            "lapack_imports": imports, "result": result}


def clapack(windows, selected, args):
    work = args.work
    source, origin = unpack("clapack", args.archives, work)
    cmake_install(windows, selected, source, work, ["-DCMAKE_POLICY_VERSION_MINIMUM=3.5", "-DBUILD_TESTING=OFF"],
                  target="lapack")
    header_dir = only_file(source, "clapack.h").parent
    build = work / "build"
    libraries = [only_file(build, filename) for filename in ("lapack.lib", "blas.lib", "libf2c.lib")]
    exe, env = native_program(windows, selected, [SOURCE / "lapack_compat.cpp"], work / "run",
                              cc_flags=[f"/I{header_dir}", "/DALMOND_CLAPACK"], link_flags=libraries)
    result = run_logged([exe], work / "result.log", cwd=exe.parent, env=env)
    return {**origin, "result": result.stdout.strip()}


def wrappers(windows, selected, args):
    if not args.onemkl_root:
        raise SetupError("The wrapper tests require a qualified LP64 --onemkl-root.")
    work = args.work
    onemkl = args.onemkl_root.resolve()
    _, links, runtime, version = onemkl_inputs(onemkl, "lp64")
    libraries = ";".join(link.as_posix() for link in links)
    runtime_dirs = tuple(dict.fromkeys(dll.parent for dll in runtime))
    blas_source, first = unpack("blaspp", args.archives, work / "blaspp")
    blas = cmake_install(windows, selected, blas_source, work / "blaspp", [
        "-Dblas=Intel MKL", "-Dblas_int=int (LP64)", "-Dblas_threaded=no",
        f"-DBLAS_LIBRARIES={libraries}", f"-DCMAKE_PREFIX_PATH={onemkl.as_posix()}",
        "-Dbuild_tests=OFF", "-Duse_openmp=OFF", "-DBUILD_SHARED_LIBS=OFF",
    ], tool_dirs=runtime_dirs)
    blas_archive = only_file(blas, "blaspp.lib")
    defines = ["/D__PRETTY_FUNCTION__=__FUNCSIG__"]
    first["result"] = run_native(windows, selected, "blaspp", work / "blaspp/run",
                                 includes=[blas / "include"], link=[blas_archive, *links], runtime=runtime_dirs,
                                 defines=defines)
    lapack_source, second = unpack("lapackpp", args.archives, work / "lapackpp")
    lartg = lapack_source / "src/lartg.cc"
    original = lartg.read_text(encoding="utf-8")
    include = '#include "lapack/fortran.h"'
    if original.count(include) != 1:
        raise SetupError(f"Unexpected include layout in {lartg}.")
    lartg.write_text(original.replace(include, "#include <complex>\n\n" + include), encoding="utf-8")
    lapack = cmake_install(windows, selected, lapack_source, work / "lapackpp", [
        f"-DCMAKE_PREFIX_PATH={blas.as_posix()};{onemkl.as_posix()}", f"-DBLAS_LIBRARIES={libraries}",
        f"-DLAPACK_LIBRARIES={libraries}",
        "-Dbuild_tests=OFF", "-Duse_openmp=OFF", "-DBUILD_SHARED_LIBS=OFF",
    ], tool_dirs=runtime_dirs)
    second["result"] = run_native(windows, selected, "lapackpp", work / "lapackpp/run",
                                  includes=[blas / "include", lapack / "include"],
                                  link=[only_file(lapack, "lapackpp.lib"), blas_archive, *links],
                                  runtime=runtime_dirs, defines=defines)
    return {"blaspp": first, "lapackpp": second, "provider": f"oneMKL {version} LP64 sequential",
            "runtime": {dll.name: artifact_sha256(dll) for dll in runtime}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--case", choices=("netlib", "clapack", "wrappers"), required=True)
    parser.add_argument("--archives", type=Path, default=ROOT / "build/q/sources14")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--blis-root", type=Path)
    parser.add_argument("--mingw-root", type=Path)
    parser.add_argument("--onemkl-root", type=Path)
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.archives = args.archives.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        selected = configuration(windows, "msvc", 20, "release", None)
        action = {"netlib": netlib, "clapack": clapack, "wrappers": wrappers}[args.case]
        result = action(windows, selected, args)
        write_json(args.work / "lapack.json", {"configuration": selected, "case": args.case, "result": result})
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-lapack: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
