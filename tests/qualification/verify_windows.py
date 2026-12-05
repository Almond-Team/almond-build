
"""Compile, link, and run a Windows language/configuration probe."""

import argparse
import json
import platform
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.windows import ROOT, checked, execute, native_commands, verify_pdb

from almond_build.integrations.configuration import (
    add_configuration_arguments, configuration, discover_profile_environment, write_profiles,
)
from almond_build.integrations.tools import DEFAULT_MANIFEST, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


def build_probe(windows, selected, root):
    directory = root.resolve() / selected["key"]
    directory.mkdir(parents=True, exist_ok=True)
    compiler, linker, environment = native_commands(windows, selected)
    source = ROOT / "tests" / "windows" / f"cpp{selected['cppstd']}.cpp"
    obj, exe, pdb = directory / "probe.obj", directory / "probe.exe", directory / "probe.pdb"
    compile_command = [*compiler, f"/Fo{obj}", source]
    checked(compile_command, directory, environment)
    link_command = [*linker, f"/OUT:{exe}", f"/PDB:{pdb}", obj, "kernel32.lib"]
    checked(link_command, directory, environment)
    message = checked([exe], directory, environment).strip()
    if message != f"almond-build-cpp{selected['cppstd']}":
        raise SetupError(f"Unexpected output from {exe}: {message!r}")
    result = {
        "os": platform.platform(), "configuration": selected["key"],
        "sdk": windows["sdk"], "toolset": selected["msvc_toolset"],
        "compile": [str(x) for x in compile_command], "link": [str(x) for x in link_command],
        "run": message,
    }
    if selected["mode"] in {"release-debug-info", "profile"}:
        required_link_flags = {"/DEBUG:FULL", "/OPT:REF", "/OPT:ICF", "/INCREMENTAL:NO"}
        if "/O2" not in compile_command or not required_link_flags.issubset(link_command):
            raise SetupError("Optimized debug-info probe is missing required compile or link flags.")
        result["pdb"] = verify_pdb(exe, pdb, Path(windows["clang_cl"]["path"]).parent,
                                   directory, environment)
    if selected["cppstd"] == 20:
        probe = execute([
            *compiler, f"/Fo{directory / 'cpp23-rejected.obj'}",
            ROOT / "tests" / "windows" / "cpp23.cpp",
        ], directory, environment)
        if not probe.returncode or not re.search(r"\bexpected\b", probe.stdout):
            raise SetupError(f"The C++20 compiler did not reject std::expected:\n{probe.stdout}")
        result["cpp23_rejected_in_cpp20"] = True
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    add_configuration_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--output", type=Path, default=ROOT / "build/qualification/windows/probes")
    args = parser.parse_args()
    try:
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        selected = configuration(windows, args.compiler, args.cppstd, args.mode, args.runtime,
                                 args.instrument_package)
        result = build_probe(windows, selected, args.output)
        if args.write_profiles:
            result["profiles"] = write_profiles(args.profile_dir or args.output, selected, windows)
    except (SetupError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"verify-windows: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
