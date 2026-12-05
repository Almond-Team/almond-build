"""Verify an offline Crashpad minidump against the release DLL and its PDB."""

import argparse
import os
import shutil
import struct
import subprocess
import sys
import time
import uuid
import zipfile
from pathlib import Path, PureWindowsPath

from numerical_fixture import graph_flags, native_program
from verify_release import FIXTURE, LIBRARY, RELEASE
from verify_windows import verify_pdb

from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.conan_graph import packages, read_json, run_logged, write_json
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


EXCEPTION = 0xE0421709


def dump_identity(path, module):
    data = path.read_bytes()
    if data[:4] != b"MDMP":
        raise SetupError(f"Expected a minidump: {path}.")
    count, directory = struct.unpack_from("<II", data, 8)
    streams = {}
    for index in range(count):
        kind, length, rva = struct.unpack_from("<III", data, directory + 12 * index)
        if rva + length > len(data):
            raise SetupError(f"Invalid stream bounds in {path}.")
        streams[kind] = rva
    exception = struct.unpack_from("<I", data, streams[6] + 8)[0]
    offset = streams[4]
    module_count, = struct.unpack_from("<I", data, offset)
    for index in range(module_count):
        record = offset + 4 + 108 * index
        name_rva, = struct.unpack_from("<I", data, record + 20)
        size, = struct.unpack_from("<I", data, name_rva)
        name = data[name_rva + 4:name_rva + 4 + size].decode("utf-16-le")
        if PureWindowsPath(name).name.casefold() == module.casefold():
            cv_size, cv_rva = struct.unpack_from("<II", data, record + 76)
            codeview = data[cv_rva:cv_rva + cv_size]
            if codeview[:4] != b"RSDS" or len(codeview) < 24:
                raise SetupError(f"Missing CodeView identity for {module}.")
            return {"guid": str(uuid.UUID(bytes_le=codeview[4:20])).upper(),
                    "age": struct.unpack_from("<I", codeview, 20)[0], "exception": f"0x{exception:08x}"}
    raise SetupError(f"Module {module} is absent from {path}.")


def verify(args, windows):
    release = args.release.resolve()
    recorded = read_json(release / "qualification.json")
    graph = read_json(args.crashpad_graph)
    crashpad, = [node for node in packages(graph) if node["ref"].startswith("sentry-crashpad/0.6.5#")]
    handler = Path(crashpad["package_folder"]) / "bin/crashpad_handler.exe"
    if not handler.is_file():
        raise SetupError(f"Crashpad handler is unavailable at {handler}.")
    selected = configuration(windows, "msvc", 20, "release-debug-info", "dynamic")
    cc, ld, runtime = graph_flags(graph, {"sentry-crashpad": {
        "root", "crashpad_client", "crashpad_util", "crashpad_compat", "crashpad_mini_chromium",
    }})
    unpacked = args.package.resolve()
    exe, _ = native_program(
        windows, selected, [FIXTURE / "consumer/crash.cpp"], args.work / "native",
        cc_flags=[*cc, "/DNOMINMAX", f"/I{unpacked / 'include'}"],
        link_flags=[*ld, "advapi32.lib", unpacked / "lib/almond_release_fixture.lib"], runtime=runtime,
    )
    for name in (LIBRARY, "openblas.dll"):
        shutil.copyfile(release / "runtime" / name, exe.parent / name)
    dll = exe.parent / LIBRARY
    if artifact_sha256(dll) != recorded["symbols"][LIBRARY]["binary_sha256"]:
        raise SetupError("The crash probe did not use the released DLL.")

    database = args.work / "database"
    system = os.environ["SystemRoot"]
    environment = {"SystemRoot": system, "PATH": str(Path(system) / "System32")}
    crashed = run_logged([exe, handler, database], args.work / "crash.log",
                         cwd=exe.parent, env=environment, check=False, timeout=30)
    if crashed.returncode & 0xFFFFFFFF != EXCEPTION:
        raise SetupError(f"Expected the fixture exception, got 0x{crashed.returncode & 0xFFFFFFFF:08x}.")
    deadline = time.monotonic() + 10
    dumps = list(database.rglob("*.dmp"))
    while not dumps and time.monotonic() < deadline:
        time.sleep(0.2)
        dumps = list(database.rglob("*.dmp"))
    if len(dumps) != 1:
        raise SetupError(f"Expected one local Crashpad minidump: {dumps}.")
    dump = dumps[0]
    found = dump_identity(dump, LIBRARY)
    expected = recorded["symbols"][LIBRARY]["pdb"]
    if (found["guid"] != expected["guid"].upper() or found["age"] != expected["age"]
            or found["exception"] != f"0x{EXCEPTION:08x}"):
        raise SetupError(f"The minidump identity differs from the release symbols: {found}.")

    symbols = args.work / "symbols"
    symbols.mkdir()
    with zipfile.ZipFile(release / "symbols.zip") as archive:
        pdb = symbols / expected["path"]
        pdb.write_bytes(archive.read(pdb.name))
    expected_hash = recorded["symbols"][LIBRARY]["pdb_sha256"]
    if artifact_sha256(pdb) != expected_hash:
        raise SetupError("The extracted release PDB hash differs from its manifest.")
    llvm = Path(windows["clang_cl"]["path"]).parent
    verify_pdb(dll, pdb, llvm, args.work, os.environ)
    shutil.copyfile(exe.with_suffix(".pdb"), symbols / "probe.pdb")
    stack = run_logged([args.cdb.resolve(), "-sins", "-y", symbols, "-i", exe.parent, "-z", dump,
                        "-c", ".reload /f almond_release_fixture.dll; .ecxr; kb; q"],
                       args.work / "symbolized.log", cwd=args.work, timeout=45)
    if "almond_release_fixture!almond::release_fixture::qualification_crash" not in stack.stdout:
        raise SetupError("CDB could not resolve the faulting release frame from its PDB.")
    write_json(args.work / "crashpad.json", {
        "release": RELEASE, "crashpad": crashpad["ref"], "crashpad_package": crashpad["package_id"],
        "crashpad_revision": crashpad["prev"], "handler_sha256": artifact_sha256(handler),
        "dump": str(dump), "dump_sha256": artifact_sha256(dump), "identity": found,
        "release_dll_sha256": artifact_sha256(dll), "pdb_sha256": expected_hash,
        "stack": "symbolized.log", "uploads_enabled": False,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--crashpad-graph", type=Path, required=True)
    parser.add_argument("--cdb", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        verify(args, windows)
    except (OSError, KeyError, ValueError, struct.error, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-release-crash: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
