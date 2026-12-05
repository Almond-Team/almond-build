"""Verify an explicit Windows oneMKL or BLIS SDK and its local Conan packaging."""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

from numerical_fixture import native_program, visual_studio_environment
from verify_blas import imported_dlls
from verify_windows import ROOT

from almond_build.integrations.conan_graph import Conan, package_records, packages, profiles, run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment, write_profiles
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


SOURCE = ROOT / "examples/qualification/vendor-blas"
WHEELS = {
    "mkl": "70703b7420be0da05cf7d7dc84f910e2ef9c49479bd850d423389c19b9ac3c58",
    "mkl-devel": "be255260f8651bdec6043fb92a1c7523b818da29108b61d0273464d81e7a7a38",
    "mkl-include": "762afb620d21584d2e74021a22ac84779279a5b40977aae11f3754cc65453448",
}
BLIS_SOURCE_SHA256 = "901752ec596cd63421ea45a6a06a9f34491cf5ae01cea412ece05f97a2690a96"
BLIS_FLAGS = ["--enable-shared", "--disable-static", "--enable-cblas", "--disable-threading",
              "--blas-int-size=32", "generic"]


def extract_wheels(wheels, output):
    for package, digest in WHEELS.items():
        path = wheels / f"{package}.whl"
        if artifact_sha256(path) != digest:
            raise SetupError(f"Unexpected digest for the Intel oneMKL 2026.2.2 wheel: {path}")
        with zipfile.ZipFile(path) as archive:
            for entry in archive.infolist():
                parts = PurePosixPath(entry.filename).parts
                if entry.is_dir():
                    continue
                if len(parts) >= 5 and parts[1:3] == ("data", "Library") and parts[3] in {"include", "lib", "bin"}:
                    suffix = Path(*parts[3:])
                elif len(parts) == 2 and parts[-1] in {"LICENSE.txt", "METADATA"}:
                    suffix = Path("licenses", f"{package}-{parts[-1]}")
                else:
                    continue
                destination = (output / suffix).resolve()
                if not destination.is_relative_to(output):
                    raise SetupError(f"Intel distribution member escapes the SDK: {entry.filename}")
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as stream, destination.open("wb") as target:
                    shutil.copyfileobj(stream, target)
    write_json(output / "wheels.json", {"version": "2026.2.2", "sha256": WHEELS})
    return output


def locate(sdk, choices, description):
    for relative in choices:
        path = sdk / relative
        if path.is_file():
            return path
    raise SetupError(f"{description} is missing under {sdk}. Expected {', '.join(choices)}.")


def onemkl_inputs(sdk, abi):
    if (sdk / "mkl/latest").is_dir():
        sdk = (sdk / "mkl/latest").resolve()
    header = locate(sdk, ["include/mkl_version.h"], "oneMKL development headers")
    numbers = dict(re.findall(r"^\s*#\s*define\s+(__INTEL_MKL(?:_MINOR|_UPDATE)?__)\s+(\d+)",
                              header.read_text(encoding="utf-8"), re.M))
    version = ".".join(numbers[key] for key in ("__INTEL_MKL__", "__INTEL_MKL_MINOR__", "__INTEL_MKL_UPDATE__"))
    names = (f"mkl_intel_{abi}_dll", "mkl_sequential_dll", "mkl_core_dll")
    libraries = [locate(sdk, [f"lib/{name}.lib", f"lib/intel64/{name}.lib"], "oneMKL layer import library")
                 for name in names]
    root = next((p for p in (sdk / "bin", sdk / "redist/intel64", sdk / "bin/intel64")
                 if any(p.glob("mkl_sequential*.dll"))), None)
    if root is None:
        raise SetupError(f"Missing oneMKL sequential runtime DLLs at {sdk}.")
    prefixes = (f"mkl_intel_{abi}.", "mkl_sequential.", "mkl_core.", "mkl_def.", "mkl_avx", "mkl_mc",
                "mkl_vml_def.", "mkl_vml_avx", "mkl_vml_mc")
    runtime = sorted(path for path in root.glob("mkl*.dll") if path.name.startswith(prefixes))
    if not all(any(path.name.startswith(prefix) for path in runtime) for prefix in ("mkl_sequential.", "mkl_core.")):
        raise SetupError(f"Incomplete oneMKL {abi.upper()} sequential layer in {root}.")
    return header.parent, libraries, runtime, version


def blis_inputs(sdk):
    header = locate(sdk, ["include/blis.h", "include/blis/blis.h"], "BLIS headers")
    library = locate(sdk, ["lib/blis.lib", "lib/libblis.lib", "bin/blis.lib", "bin/libblis.lib"],
                     "BLIS import library")
    runtimes = [path for group in ("lib", "bin") for glob in ("blis*.dll", "libblis*.dll")
                for path in (sdk / group).glob(glob)]
    if len(runtimes) != 1:
        raise SetupError(f"Expected one BLIS runtime DLL under {sdk}/bin or {sdk}/lib.")
    return header.parent, [library], runtimes, None


def build_blis(windows, selected, args):
    source = args.blis_source.resolve()
    if artifact_sha256(source) != BLIS_SOURCE_SHA256:
        raise SetupError(f"Unexpected digest for the BLIS 2.1 source: {source}")
    if args.abi != "lp64" or args.threading != "sequential" or args.isa != "generic":
        raise SetupError("Source qualification covers BLIS generic, LP64 and sequential threading.")
    sdk = args.work / "sdk"
    bash = args.msys2_root.resolve() / "usr/bin/bash.exe"
    make = bash.with_name("make.exe")
    if not bash.is_file() or not make.is_file():
        raise SetupError(f"BLIS source build needs the existing MSYS2 bash and make under {bash.parent}.")
    with tarfile.open(source) as archive:
        archive.extractall(args.work, filter="data")
    unpacked = args.work / "blis-2.1"
    env = visual_studio_environment(windows, selected)
    llvm = Path(windows["clang_cl"]["path"]).parent
    env["PATH"] = os.pathsep.join([str(llvm), str(bash.parent), env["PATH"]])
    env.update({"CC": "clang", "CXX": "clang++", "AR": "llvm-ar", "AS": "llvm-as", "RANLIB": "echo",
                "MSYSTEM": "MSYS"})
    prefix = f"/{sdk.drive[0].lower()}{sdk.as_posix()[2:]}"
    command = ["./configure", f"--prefix={prefix}", *BLIS_FLAGS]
    with (args.work / "blis-build.log").open("w", encoding="utf-8") as log:
        result = subprocess.run([bash, "--noprofile", "--norc", "-c", shlex.join(command) + " && make -j3 install"],
                                cwd=unpacked, env=env, stdout=log, stderr=subprocess.STDOUT,
                                timeout=900, creationflags=subprocess.CREATE_NO_WINDOW, check=False)
    if result.returncode:
        raise SetupError(f"BLIS source build exited with {result.returncode}. See {args.work / 'blis-build.log'}.")
    (sdk / "licenses").mkdir()
    shutil.copyfile(unpacked / "LICENSE", sdk / "licenses/BLIS-LICENSE")
    write_json(sdk / "source.json", {"release": "2.1", "sha256": BLIS_SOURCE_SHA256,
                                     "compiler": windows["clang_cl"]["version"], "configure": BLIS_FLAGS})
    return sdk


def execute(windows, selected, inputs, vendor, abi, isa, threading, work, prove_mismatch=False):
    include, lib, dll, version = inputs
    bits = 32 if abi == "lp64" else 64
    defines = [f"/DALMOND_VENDOR_INDEX_BITS={bits}"]
    if vendor == "onemkl":
        defines.append("/DALMOND_ONEMKL")
        if bits == 64:
            defines.append("/DMKL_ILP64")
    else:
        defines.append("/Zc:preprocessor")
    exe, env = native_program(windows, selected, [SOURCE / "probe.cpp"], work,
                              cc_flags=[f"/I{include}", *defines], link_flags=lib)
    env = {key: value for key, value in env.items()
           if not key.upper().startswith(("BLIS_", "MKL_", "OMP_"))}
    system = Path(os.environ["SystemRoot"]) / "System32"
    env["PATH"] = os.pathsep.join([*dict.fromkeys(str(path.parent) for path in dll), str(system)])
    arguments = [bits, isa, threading] if vendor == "blis" else []
    output = run_logged([exe, *arguments], work / "run.log", cwd=work, env=env).stdout.strip()
    if vendor == "onemkl" and f"oneMKL version={version} " not in output:
        raise SetupError(f"oneMKL SDK headers and runtime version disagree at {work}.")
    if vendor == "blis":
        version = re.search(r"BLIS version=(\S+)", output)[1]
    negatives = {}
    if prove_mismatch:
        for label, bad in (("abi", [64 if bits == 32 else 32, isa, threading]),
                           ("isa", [bits, "incompatible-isa", threading]),
                           ("threading", [bits, isa, "incompatible-threading"])):
            result = run_logged([exe, *bad], work / f"reject-{label}.log", env=env, check=False)
            if result.returncode != 2 or "BLIS expected ABI=" not in result.stderr:
                raise SetupError(f"BLIS did not reject the requested {label}.")
            negatives[label] = result.stderr.strip()
    imports = sorted(imported_dlls(Path(windows["clang_cl"]["path"]).parent, exe, work / "imports.log"))
    return {"version": version, "output": output, "imports": imports, "rejections": negatives,
            "runtime": {path.name: artifact_sha256(path) for path in dll}}


def package_sdk(windows, selected, args, inputs, receipt):
    work = args.work / "package"
    staging = work / "sdk"
    include, libraries, runtime, _ = inputs
    shutil.copytree(include, staging / "include")
    for group, files in (("lib", libraries), ("bin", runtime)):
        directory = staging / group
        directory.mkdir()
        for file in files:
            name = "blis.lib" if group == "lib" and args.vendor == "blis" else file.name
            shutil.copyfile(file, directory / name)
    licenses = args.vendor_root / "licenses"
    if not licenses.is_dir():
        raise SetupError("SDK packaging needs the original license files under the explicit SDK root's licenses/.")
    shutil.copytree(licenses, staging / "licenses")
    files = {path.relative_to(staging).as_posix(): artifact_sha256(path) for path in sorted(staging.rglob("*"))
             if path.is_file()}
    origin = {
        "vendor": args.vendor, "version": receipt["version"], "index_abi": args.abi, "threading": args.threading,
        "isa": args.isa if args.vendor == "blis" else None, "files": files,
    }
    if (args.vendor_root / "wheels.json").is_file():
        origin["wheels"] = json.loads((args.vendor_root / "wheels.json").read_text(encoding="utf-8"))
    if (args.vendor_root / "source.json").is_file():
        origin["source"] = json.loads((args.vendor_root / "source.json").read_text(encoding="utf-8"))
    write_json(staging / "origin.json", origin)
    profile_dir = Path(write_profiles(work / "profiles", selected, windows)["directory"])
    conan = Conan(work / "c")
    options = {
        "provider": args.vendor, "version_tag": receipt["version"], "index_abi": args.abi,
        "origin": artifact_sha256(staging / "origin.json"),
    }
    arguments = [item for name, value in options.items()
                 for item in ("-o:h", f"almond-qualification-vendor-blas/*:{name}={value}")]
    result = conan.run("export-pkg", SOURCE, *profiles(profile_dir), *arguments,
                       "-c:h", f"user.almond:vendor_root={staging.as_posix()}",
                       "--no-remote", "--format=json", log=work / "export-pkg.log")
    graph = json.loads(result.stdout)
    write_json(work / "conan-graph.json", graph)
    identity, = package_records(graph)
    node, = packages(graph)
    prefix = Path(node["package_folder"])
    packaged = (onemkl_inputs(prefix, args.abi) if args.vendor == "onemkl" else
                (prefix / "include", [prefix / "lib/blis.lib"], list((prefix / "bin").glob("*.dll")), None))
    executed = execute(windows, selected, packaged, args.vendor, args.abi, args.isa, args.threading, work / "run")
    if executed["output"] != receipt["output"]:
        raise SetupError("The packaged SDK did not reproduce the external SDK result.")
    return {"package": identity, "result": executed, "origin_sha256": options["origin"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--vendor", choices=("onemkl", "blis"), required=True)
    origin = parser.add_mutually_exclusive_group(required=True)
    origin.add_argument("--vendor-root", type=Path)
    origin.add_argument("--mkl-wheels", type=Path)
    origin.add_argument("--blis-source", type=Path)
    parser.add_argument("--msys2-root", type=Path)
    parser.add_argument("--abi", choices=("lp64", "ilp64"), default="lp64")
    parser.add_argument("--isa", default="generic", help="Required BLIS ISA")
    parser.add_argument("--threading", choices=("sequential", "pthreads", "openmp"), default="sequential")
    parser.add_argument("--package", action="store_true", help="Test a local-only Conan export of the SDK")
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        if args.vendor == "onemkl" and args.threading != "sequential":
            raise SetupError("The oneMKL qualification covers the sequential layer.")
        if args.mkl_wheels and args.vendor != "onemkl":
            raise SetupError("--mkl-wheels is only for oneMKL.")
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        selected = configuration(windows, "msvc", 20, "release", None)
        if args.blis_source:
            if args.vendor != "blis" or not args.msys2_root:
                raise SetupError("--blis-source requires --vendor blis and --msys2-root.")
            args.vendor_root = build_blis(windows, selected, args)
        elif args.mkl_wheels:
            args.vendor_root = extract_wheels(args.mkl_wheels.resolve(), args.work / "sdk")
        else:
            args.vendor_root = args.vendor_root.resolve()
        inputs = (onemkl_inputs(args.vendor_root, args.abi) if args.vendor == "onemkl" else
                  blis_inputs(args.vendor_root))
        result = execute(windows, selected, inputs, args.vendor, args.abi, args.isa, args.threading,
                         args.work / "external", prove_mismatch=args.vendor == "blis")
        receipt = {"configuration": selected, "root": str(args.vendor_root), "result": result}
        if args.package:
            receipt["packaged"] = package_sdk(windows, selected, args, inputs, result)
        write_json(args.work / "vendor-blas.json", receipt)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-vendor-blas: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
