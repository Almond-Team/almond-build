
"""Read the native Windows tools selected for the current workspace."""

import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path


class SetupError(RuntimeError):
    """A required tool or environment setting is unavailable or incompatible."""


def run_tool(arguments, *, expected_codes=(0,), environment=None, timeout=30):
    try:
        result = subprocess.run(
            [str(argument) for argument in arguments],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            env=environment,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SetupError(f"Cannot run {arguments[0]}: {error}") from error
    if result.returncode not in expected_codes:
        raise SetupError(
            f"{arguments[0]} exited with {result.returncode}: {result.stdout.strip()}"
        )
    return result.stdout


def _file(path):
    if not path.is_file():
        raise SetupError(f"Required file not found: {path}")
    return path


def visual_studio_installation(explicit_root):
    if explicit_root:
        return Path(explicit_root).resolve(), "explicit"
    vswhere = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    vswhere = vswhere / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    output = run_tool(
        [_file(vswhere), "-latest", "-products", "*", "-requires",
         "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-format", "json", "-utf8"]
    )
    installations = json.loads(output)
    if not installations:
        raise SetupError("No Visual Studio installation with the MSVC x64 tools was found.")
    return Path(installations[0]["installationPath"]).resolve(), "vswhere"


def _msvc(vs_root, selected_toolset):
    vs_root, source = visual_studio_installation(vs_root)
    if not selected_toolset:
        default = vs_root / "VC" / "Auxiliary" / "Build" / "Microsoft.VCToolsVersion.default.txt"
        selected_toolset = _file(default).read_text(encoding="utf-8-sig").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", selected_toolset):
        raise SetupError(f"Specify an installed MSVC toolset version, got {selected_toolset!r}.")
    root = vs_root / "VC" / "Tools" / "MSVC" / selected_toolset
    binaries = root / "bin" / "Hostx64" / "x64"
    compiler = _file(binaries / "cl.exe")
    linker = _file(binaries / "link.exe")
    banner = run_tool([compiler, "/?"]).splitlines()[0]
    version = re.search(r"\b19\.\d+\.\d+\b", banner)
    if not version or not re.search(r"\bx64\b", banner, re.IGNORECASE):
        raise SetupError(f"Cannot confirm the MSVC x64 compiler at {compiler}: {banner}")
    linker_banner = run_tool([linker, "/?"], expected_codes=(0, 1100)).splitlines()[0]
    linker_version = re.search(r"\b\d+\.\d+\.\d+(?:\.\d+)?\b", linker_banner)
    if not linker_version:
        raise SetupError(f"Cannot read the linker version at {linker}: {linker_banner}")

    markers = _file(root / "include" / "yvals_core.h").read_text(encoding="utf-8-sig")
    stl = re.search(r"^#define\s+_MSVC_STL_VERSION\s+(\d+)", markers, re.MULTILINE)
    update = re.search(r"^#define\s+_MSVC_STL_UPDATE\s+(\d+)", markers, re.MULTILINE)
    if not stl or not update:
        raise SetupError(f"Cannot identify MSVC STL in {root / 'include'}.")
    return {
        "path": str(compiler),
        "version": version[0],
        "architecture": "x64",
        "source": source,
        "installation": str(vs_root),
        "toolset": selected_toolset,
        "root": str(root),
        "linker": str(linker),
        "linker_version": linker_version[0],
        "stl": {"version": stl[1], "update": update[1], "path": str(root / "include")},
    }


def _clang(explicit_path):
    path = explicit_path or shutil.which("clang-cl")
    if not path:
        raise SetupError("clang-cl was not found. Set --clang-cl to an x64 LLVM driver.")
    path = _file(Path(path).resolve())
    output = run_tool([path, "--version"])
    version = re.search(r"\bclang version (\d+\.\d+\.\d+)", output)
    target = re.search(r"^Target: (x86_64-[^\s]*windows-msvc[^\s]*)", output, re.MULTILINE)
    if not version or not target:
        raise SetupError(f"{path} does not report a Windows x64 MSVC target.")
    return {
        "path": str(path),
        "version": version[1],
        "architecture": "x64",
        "target": target[1],
        "build": output.splitlines()[0],
        "source": "explicit" if explicit_path else "PATH",
    }


def _sdk_root(explicit_root):
    if explicit_root:
        return Path(explicit_root).resolve(), "explicit"
    if os.environ.get("WindowsSdkDir"):
        return Path(os.environ["WindowsSdkDir"]).resolve(), "WindowsSdkDir"
    if sys.platform == "win32":
        import winreg

        key = r"SOFTWARE\Microsoft\Windows Kits\Installed Roots"
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | view) as registry:
                    root, _ = winreg.QueryValueEx(registry, "KitsRoot10")
                return Path(root).resolve(), "KitsRoot10 registry"
            except FileNotFoundError:
                continue
    raise SetupError("Windows SDK root not found. Set --sdk-root to the installed Windows Kits/10.")


def _sdk(explicit_root, selected_version):
    root, source = _sdk_root(explicit_root)
    if not selected_version and source == "WindowsSdkDir":
        selected_version = os.environ.get("WindowsSDKVersion", "").strip("\\/") or None
    versions = []
    include = root / "Include"
    if include.is_dir():
        for candidate in include.iterdir():
            version = candidate.name
            if not re.fullmatch(r"10\.\d+\.\d+\.\d+", version):
                continue
            inputs = (
                candidate / "um" / "Windows.h",
                candidate / "shared" / "winapifamily.h",
                candidate / "ucrt" / "stdlib.h",
                root / "Lib" / version / "um" / "x64" / "Kernel32.lib",
                root / "Lib" / version / "ucrt" / "x64" / "ucrt.lib",
                root / "bin" / version / "x64" / "rc.exe",
            )
            if all(file.is_file() for file in inputs):
                versions.append(version)
    versions.sort(key=lambda version: tuple(map(int, version.split("."))), reverse=True)
    if not versions or (selected_version and selected_version not in versions):
        available = ", ".join(versions) or "none"
        raise SetupError(
            f"Windows SDK {selected_version or 'for x64'} is incomplete or unavailable at {root}. "
            f"Complete x64 SDKs: {available}."
        )
    sdk = {
        "root": str(root), "version": selected_version or versions[0],
        "architecture": "x64", "source": source,
    }
    if os.environ.get("ImageOS"):
        sdk["runner_image"] = {"name": os.environ["ImageOS"], "version": os.environ.get("ImageVersion")}
    return sdk


def add_windows_arguments(parser):
    parser.add_argument("--vs-root", type=Path, help="Visual Studio installation directory")
    parser.add_argument("--msvc-toolset", help="Exact installed MSVC toolset directory version")
    parser.add_argument("--clang-cl", type=Path, help="Path to the Windows x64 clang-cl driver")
    parser.add_argument("--sdk-root", type=Path, help="Windows Kits/10 installation directory")
    parser.add_argument("--sdk-version", help="Exact Windows SDK version")


def discover_windows(args):
    if sys.platform != "win32" or platform.machine().lower() not in {"amd64", "x86_64"}:
        raise SetupError("Windows x64 is required for the Windows toolchain.")
    sdk = _sdk(args.sdk_root, args.sdk_version)
    return {
        "msvc": _msvc(args.vs_root, args.msvc_toolset),
        "clang_cl": _clang(args.clang_cl),
        "sdk": sdk,
    }
