"""Native Windows commands shared by the qualification scenarios."""

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from almond_build.integrations.symbols import pdb_identity
from almond_build.integrations.windows import SetupError


def execute(command, directory, environment):
    return subprocess.run(
        [str(x) for x in command], cwd=directory, env=environment, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=120, check=False,
    )


def checked(command, directory, environment):
    result = execute(command, directory, environment)
    if result.returncode:
        raise SetupError(f"{command[0]} exited with {result.returncode}:\n{result.stdout}")
    return result.stdout


def verify_pdb(exe, pdb, llvm_dir, directory, environment):
    codeview = checked([llvm_dir / "llvm-readobj.exe", "--coff-debug-directory", exe],
                       directory, environment)
    summary = checked([llvm_dir / "llvm-pdbutil.exe", "dump", "-summary", pdb],
                      directory, environment)
    return pdb_identity(exe, pdb, codeview, summary)


def native_commands(windows, selected):
    toolset = Path(windows["msvc"]["root"])
    sdk = Path(windows["sdk"]["root"])
    sdk_version = selected["sdk_version"]
    includes = sdk / "Include" / sdk_version
    libraries = sdk / "Lib" / sdk_version
    environment = os.environ.copy()
    for name in ("CL", "_CL_", "LINK", "_LINK_", "INCLUDE", "LIB", "LIBPATH"):
        environment.pop(name, None)
    environment["VSLANG"] = "1033"
    runtime_dirs = selected.get("diagnostic", {}).get("runtime_dirs", [])
    if runtime_dirs:
        environment["PATH"] = os.pathsep.join([*runtime_dirs, environment.get("PATH", "")])
    compiler = [
        selected["compiler_path"], "/nologo", "/c", *selected["compile_flags"],
        *(f"/I{path}" for path in
          (toolset / "include", includes / "ucrt", includes / "um", includes / "shared")),
    ]
    linker = [
        selected["linker_path"], "/NOLOGO", "/MACHINE:X64", *selected["link_flags"],
        *(f"/LIBPATH:{path}" for path in
          (toolset / "lib/x64", libraries / "ucrt/x64", libraries / "um/x64")),
    ]
    return compiler, linker, environment
