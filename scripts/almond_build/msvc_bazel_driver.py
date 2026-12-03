"""Expose MSVC diagnostics and imported IFC dependencies to Bazel."""

import os
import subprocess
import sys
from pathlib import Path


def imported_ifcs():
    modmap = os.environ.get("ALMOND_BAZEL_MODMAP")
    if modmap:
        for line in Path(modmap).read_text(encoding="utf-8").splitlines():
            flag, _, reference = line.partition(" ")
            if flag == "/reference":
                _, _, ifc = reference.partition("=")
                if ifc:
                    yield ifc.strip().strip('"')


def main():
    # Detached MSVC uses the Windows ANSI code page during compilation and scanning.
    result = subprocess.run(
        sys.argv[1:], capture_output=True, creationflags=subprocess.DETACHED_PROCESS,
    )
    sys.stdout.buffer.write(result.stdout.decode("mbcs", errors="replace").encode("utf-8"))
    sys.stderr.buffer.write(result.stderr.decode("mbcs", errors="replace").encode("utf-8"))
    if result.returncode == 0:
        # Bazel 9.2 keeps /showIncludes dependencies in the action cache. It drops
        # discovered IFCs unless they are reported with those dependencies.
        dependencies = tuple(imported_ifcs())
        if dependencies and result.stdout and not result.stdout.endswith(b"\n"):
            sys.stdout.buffer.write(b"\n")
        for ifc in dependencies:
            sys.stdout.buffer.write(f"Note: including file: {ifc}\n".encode("utf-8"))
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
