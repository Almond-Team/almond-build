"""Report Windows HIP SDK components, driver adapters, and runtime devices independently."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from verify_windows import ROOT

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.windows import SetupError, run_tool


def sdk_root(explicit):
    if explicit:
        return explicit.resolve(), "explicit"
    for variable in ("HIP_PATH", "ROCM_PATH"):
        if os.environ.get(variable):
            return Path(os.environ[variable]).resolve(), variable
    installed = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "AMD/ROCm"
    versions = sorted(
        (path for path in installed.glob("*") if path.is_dir() and re.fullmatch(r"\d+(?:\.\d+)*", path.name)),
        key=lambda path: tuple(int(part) for part in path.name.split(".")),
        reverse=True,
    )
    return (versions[0], "Program Files") if versions else (None, None)


def windows_inventory():
    command = (
        "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
        "$os=Get-CimInstance Win32_OperatingSystem -ErrorAction Stop; "
        "$display=@(Get-CimInstance Win32_VideoController -ErrorAction Stop | "
        "Select-Object Name,DriverVersion,PNPDeviceID); "
        "ConvertTo-Json -Compress -Depth 4 -InputObject "
        "@{edition=$os.Caption;build=$os.BuildNumber;display=$display}"
    )
    return json.loads(run_tool([
        "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command,
    ]))


def file_at(root, *candidates):
    if root is None:
        return None
    return next((root / name for name in candidates if (root / name).is_file()), None)


def probe(explicit, work):
    root, source = sdk_root(explicit)
    host = windows_inventory()
    amd = [adapter for adapter in host["display"] if (adapter.get("PNPDeviceID") or "").upper().startswith(
        "PCI\\VEN_1002&"
    )]
    stamp = file_at(root, ".info/version")
    compiler = file_at(root, "lib/llvm/bin/amdclang++.exe", "bin/amdclang++.exe", "bin/clang++.exe")
    runtime = sorted((root / "bin").glob("amdhip64*.dll")) if root else []
    components = {
        "driver_frontend": file_at(root, "bin/hipcc.exe", "bin/hipcc.bat"),
        "compiler": compiler,
        "hip_header": file_at(root, "include/hip/hip_runtime.h"),
        "import_library": file_at(root, "lib/amdhip64.lib"),
        "device_query": file_at(root, "bin/hipInfo.exe"),
    }
    report = {
        "windows": host, "driver": {"amd_adapters": amd},
        "sdk": {"root": str(root) if root else None, "source": source,
                "version": stamp.read_text(encoding="utf-8").strip() if stamp else None},
        "components": {name: str(path) if path else None for name, path in components.items()},
        "runtime_dlls": [str(path) for path in runtime],
        "math_dlls": {name: [str(path) for path in sorted((root / "bin").glob(f"{name}*.dll"))] if root else []
                      for name in ("rocblas", "rocsolver", "hipblas")},
        "device_query": {"status": "missing-sdk-components"},
    }
    if root is not None:
        env = os.environ | {"PATH": os.pathsep.join((str(root / "bin"), str(root / "lib/llvm/bin"),
                                                      os.environ.get("PATH", "")))}
        if compiler:
            result = run_logged([compiler, "--version"], work / "compiler.log", cwd=work, env=env, check=False,
                                timeout=45)
            report["compiler_exit"] = result.returncode
            report["compiler_version"] = result.stdout.splitlines()[0] if result.stdout else None
        if components["device_query"] and runtime:
            result = run_logged([components["device_query"]], work / "hipinfo.log", cwd=work, env=env, check=False,
                                timeout=45)
            diagnostics = [line for line in (result.stdout + result.stderr).splitlines() if line.strip()]
            error = re.search(r"HIP API error\s*=\s*(\d+)", "\n".join(diagnostics))
            code = int(error[1]) if error else None
            status = "no-device" if code == 100 else "failed" if result.returncode else "reported"
            report["device_query"] = {"status": status, "exit": result.returncode, "hip_error": code,
                                      "log": "hipinfo.log", "summary": diagnostics[:5]}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hip-root", type=Path, help="Specify one HIP SDK or unpacked TheRock Core prefix")
    parser.add_argument("--work", type=Path, default=ROOT / "build/qualification/hip-sdk")
    args = parser.parse_args()
    try:
        if sys.platform != "win32":
            raise SetupError("This HIP SDK discovery probe requires Windows.")
        work = args.work.resolve()
        work.mkdir(parents=True)
        write_json(work / "hip-sdk.json", probe(args.hip_root, work))
    except (OSError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-hip-sdk: {error}", file=sys.stderr)
        return 1
    print(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
