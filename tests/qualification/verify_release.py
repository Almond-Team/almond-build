"""Build and consume the Windows release fixture from an isolated Conan cache."""

import argparse
import ctypes
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from verify_blas import OPTIONS, audit_runtime, build_arguments, imported_dlls, provider_arguments
from verify_delivery import executable, save_packages
from verify_windows import ROOT, verify_pdb

from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.conan_graph import (
    Conan, graph_error, package_records, python_requires, run_logged, write_json,
)
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


FIXTURE = ROOT / "examples/qualification/release"
DEPENDENCY_LOCK = ROOT / "examples/qualification/blas/locks/openblas.lock"
RELEASE = "almond-qual-release/0.1.0"
EIGEN = "eigen/5.0.1"
OPENBLAS = "openblas/0.3.30"
EXECUTABLE = "almond_release_probe.exe"
LIBRARY = "almond_release_fixture.dll"
LAYOUT = (
    "include/almond/release_fixture.hpp",
    "modules/release_fixture.cppm",
    "lib/almond_release_fixture.lib",
    f"bin/{LIBRARY}",
    "docs/README.md",
)


def resolved(conan, source, arguments, graph_file, expected):
    graph = conan.graph(source, arguments, graph_file)
    rows = [row for row in package_records(graph) if row["context"] == "host"]
    if (graph_error(graph) or {row["reference"] for row in rows} != expected
            or any(row["binary"] not in {"Cache", "Skip"} or not row["full_reference"] for row in rows)):
        raise SetupError(f"Expected the exact cached release packages in {graph_file}: {rows}.")
    return graph, {row["reference"]: row for row in rows}


def archive_release_graph(conan, graph_file, graph, archive):
    build_recipes = [node["ref"] for node in graph["graph"]["nodes"].values()
                     if node["context"] == "build" and node.get("ref") and node["binary"] == "Skip"]
    private_inputs = [row["full_reference"] for row in package_records(graph)
                      if row["context"] == "host" and row["binary"] == "Skip"]
    save_packages(conan, graph_file, [*python_requires(graph), *build_recipes, *private_inputs], archive)


def package_path(conan, reference, folder=None):
    arguments = [f"--folder={folder}"] if folder else []
    return Path(conan.run("cache", "path", reference, *arguments).stdout.strip())


def inspect_layout(package):
    missing = [file for file in LAYOUT if not (package / file).is_file()]
    if missing:
        raise SetupError(f"Missing declared package artifacts in {package}: {', '.join(missing)}")
    return {file: artifact_sha256(package / file) for file in LAYOUT}


def check_layout(package, scratch):
    actual = inspect_layout(package)
    shutil.copytree(package, scratch)
    for file in LAYOUT:
        path = scratch / file
        backup = path.with_suffix(path.suffix + ".absent")
        path.rename(backup)
        try:
            inspect_layout(scratch)
        except SetupError as error:
            if file not in str(error):
                raise
        else:
            raise SetupError(f"Missing artifact {file} passed the release layout check.")
        finally:
            backup.rename(path)
    return {"files": actual, "missing_artifacts_detected": list(LAYOUT)}


def prepare_package(args, windows, directory):
    selected = configuration(windows, "msvc", 20, "release", "dynamic")
    profile, arguments = build_arguments(windows, selected, args.work, args.ninja)
    arguments += [*provider_arguments(windows, "msvc", args.ninja), "--no-remote"]
    options = OPTIONS | {"dynamic_arch": "False", "target": "CORE2"}
    for option, value in options.items():
        arguments.extend(("-o:h", f"openblas/*:{option}={value}"))

    seed = Conan(args.conan_home)
    dependency_arguments = [*arguments, "--lockfile", DEPENDENCY_LOCK]
    seed_graph = args.work / "seed-graph.json"
    graph, _ = resolved(seed, FIXTURE / "producer", dependency_arguments, seed_graph, {EIGEN, OPENBLAS})
    seed_archive = args.work / "seed.tgz"
    archive_release_graph(seed, seed_graph, graph, seed_archive)

    producer = Conan(args.work / "b", xmake_root=args.work / "xg1")
    producer.run("cache", "restore", seed_archive, log=args.work / "seed-restore.log")
    source = args.work / "producer"
    shutil.copytree(FIXTURE / "producer", source)
    producer.run("create", source, *dependency_arguments, f"--build={RELEASE}", log=args.work / "create.log")
    lock = directory / "conan.lock"
    producer.run("lock", "create", FIXTURE / "consumer", *dependency_arguments, "--lockfile-partial",
                 "--lockfile-out", lock, log=args.work / "lock.log")
    release_arguments = [*arguments, "--lockfile", lock]
    graph_file = args.work / "producer-graph.json"
    graph, packages = resolved(producer, FIXTURE / "consumer", release_arguments, graph_file,
                               {RELEASE, EIGEN, OPENBLAS})
    archive = directory / "packages.tgz"
    archive_release_graph(producer, graph_file, graph, archive)
    return producer, profile, selected, packages, archive, release_arguments


def verify_consumer(args, packages, archive, arguments):
    consumer = Conan(args.work / "c", xmake_root=args.work / "xg2")
    consumer.run("cache", "restore", archive, log=args.work / "restore.log")
    if consumer.editables():
        raise SetupError("The release consumer cache must contain no editable packages.")
    source = args.work / "consumer"
    shutil.copytree(FIXTURE / "consumer", source)
    graph, restored = resolved(consumer, source, arguments, args.work / "consumer-graph.json",
                               {RELEASE, EIGEN, OPENBLAS})
    if restored != packages:
        raise SetupError("The cache archive restored different package revisions or configuration.")
    consumer.run("build", source, *arguments, "--build=never", "-of", source, log=args.work / "build-consumer.log")
    exe, generated = executable(source, EXECUTABLE)
    return consumer, graph, exe, generated


def symbol_archive(producer, reference, package_dll, exe, llvm, directory, work):
    build = package_path(producer, reference, "build")
    pdbs = sorted(build.rglob("almond_release_fixture.pdb"))
    if len(pdbs) != 1:
        raise SetupError(f"Expected one link PDB for {package_dll.name} under {build}: {pdbs}.")
    pairs = ((package_dll, pdbs[0]), (exe, exe.with_suffix(".pdb")))
    manifest = {}
    with zipfile.ZipFile(directory / "symbols.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for binary, pdb in pairs:
            identity = verify_pdb(binary, pdb, llvm, work, os.environ)
            identity["path"] = pdb.name
            manifest[binary.name] = {"binary_sha256": artifact_sha256(binary), "pdb": identity,
                                     "pdb_sha256": artifact_sha256(pdb)}
            archive.write(pdb, pdb.name)
    try:
        verify_pdb(package_dll, pairs[1][1], llvm, work, os.environ)
    except SetupError as error:
        if "does not match" not in str(error):
            raise
        write_json(work / "mismatched-pdb.json", {"rejected": True, "diagnostic": str(error)})
    else:
        raise SetupError("The symbol identity check accepted the consumer PDB for the DLL.")
    write_json(directory / "symbols.json", manifest)
    return manifest


def stage_runtime(directory, work, sources, llvm):
    runtime = directory / "runtime"
    runtime.mkdir()
    runtime_sources = {source.name: source for source in sources}
    imports = {}
    for name, source in runtime_sources.items():
        shutil.copyfile(source, runtime / name)
        imports[name] = sorted(dll.lower() for dll in imported_dlls(llvm, source, work / f"{name}.imports.log"))
    if LIBRARY.lower() not in imports[EXECUTABLE] or "openblas.dll" not in imports[LIBRARY]:
        raise SetupError(f"Expected the packaged runtime chain in the PE imports: {imports}.")

    separated = work / "missing-runtime"
    shutil.copytree(runtime, separated, ignore=shutil.ignore_patterns("openblas.dll"))
    system_root = Path(os.environ["SystemRoot"])
    system = system_root / "System32"
    closure = audit_runtime(llvm, runtime / EXECUTABLE, system, work / "runtime-audit")
    try:
        audit_runtime(llvm, separated / EXECUTABLE, system, work / "missing-runtime-audit")
    except SetupError as error:
        if "Missing runtime openblas.dll" not in str(error):
            raise
        diagnostic = str(error)
    else:
        raise SetupError("Runtime audit passed without the declared OpenBLAS DLL.")
    env = {"SystemRoot": str(system_root), "PATH": str(system_root / "System32")}
    previous = ctypes.windll.kernel32.SetErrorMode(0x8003)
    try:
        missing = run_logged([separated / EXECUTABLE], work / "missing-runtime.log", cwd=separated,
                             env=env, check=False)
        complete = run_logged([runtime / EXECUTABLE], work / "runtime.log", cwd=runtime, env=env)
    finally:
        ctypes.windll.kernel32.SetErrorMode(previous)
    if (missing.returncode & 0xFFFFFFFF) != 0xC0000135 or complete.stdout.strip() != "header=13 module=13":
        raise SetupError(f"Unexpected result of the staged runtime test: {missing.returncode}, {complete.stdout!r}.")
    crt = sorted({name for names in imports.values() for name in names
                  if name.startswith(("msvcp", "vcruntime", "concrt"))})
    result = {
        "imports": imports,
        "msvc_runtime": crt,
        "files": {name: artifact_sha256(runtime / name) for name in runtime_sources},
        "closure": closure,
        "missing_dll": "openblas.dll",
        "missing_diagnostic": diagnostic,
        "missing_status": "0xc0000135",
        "isolated_path_result": complete.stdout.strip(),
        "environment": "windows-host-with-system32-path",
    }
    write_json(directory / "runtime.json", result)
    return result


def qualification(args, windows):
    directory = args.work / "release"
    directory.mkdir()
    producer, profile, selected, packages, archive, arguments = prepare_package(args, windows, directory)
    consumer, _, exe, _ = verify_consumer(args, packages, archive, arguments)
    reference = packages[RELEASE]["full_reference"]
    package = package_path(consumer, reference)
    layout = check_layout(package, args.work / "layout-probe")
    package_dll = package / "bin" / LIBRARY
    llvm = Path(windows["clang_cl"]["path"]).parent
    symbols = symbol_archive(producer, reference, package_dll, exe, llvm, directory, args.work)
    openblas = package_path(consumer, packages[OPENBLAS]["full_reference"])
    runtime = stage_runtime(directory, args.work, (exe, package_dll, openblas / "bin/openblas.dll"), llvm)
    for name in (EIGEN, OPENBLAS):
        dependency = package_path(consumer, packages[name]["full_reference"])
        shutil.copytree(dependency / "licenses", directory / "licenses" / name.replace("/", "-"))
    for name in ("host.profile", "build.profile", "selection.json"):
        shutil.copyfile(profile / name, directory / name)
    write_json(directory / "qualification.json", {
        "configuration": selected,
        "packages": packages,
        "layout": layout,
        "symbols": symbols,
        "runtime": runtime,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--conan-home", type=Path, required=True, help="Cache containing the qualified dependencies")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--ninja", type=Path)
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        qualification(args, windows)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-release: {error}", file=sys.stderr)
        return 1
    print(args.work / "release")
    return 0


if __name__ == "__main__":
    sys.exit(main())
