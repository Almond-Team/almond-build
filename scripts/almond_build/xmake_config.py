"""Activate the Windows environment prepared by the Conan Xmake generators."""

import json
import os
import shutil
import subprocess
from pathlib import Path

from .windows import SetupError


def xmake_environment(directory, expected_key=None):
    receipt = directory / "almond-toolchain.json"
    dependencies = directory / "almond-deps.json"
    activation = directory / "conanbuild.bat"
    missing = [file.name for file in (receipt, dependencies, activation) if not file.is_file()]
    if missing:
        requested = expected_key or directory.name
        raise SetupError(f"Missing Conan metadata for {requested} at {directory}: {', '.join(missing)}. "
                         "Run conan install with the matching host/build profiles.")
    prepared = json.loads(receipt.read_text(encoding="utf-8"))
    if expected_key and prepared["key"] != expected_key:
        raise SetupError(f"Expected {expected_key}, found {prepared['key']} at {directory}.")
    result = subprocess.run(
        [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/u", "/c", "call conanbuild.bat >nul && set"],
        cwd=directory, capture_output=True, encoding="utf-16-le", errors="replace", check=False,
    )
    if result.returncode:
        raise SetupError(f"Could not activate Conan build environment at {activation}.")
    environment = {}
    for line in result.stdout.splitlines():
        name, separator, value = line.partition("=")
        if name and separator:
            environment[name.upper()] = value
    environment["XMAKE_CONFIGDIR"] = str(directory / "xmake-config")
    receipt = directory / "almond-cli-xmake.json"
    if receipt.is_file():
        environment.update(json.loads(receipt.read_text(encoding="utf-8")))
    return prepared, environment


def xmake_executable(environment):
    executable = environment.get("ALMOND_XMAKE_PATH") or shutil.which("xmake", path=environment.get("PATH"))
    if not executable:
        raise SetupError("Xmake is missing. Run the Windows bootstrap.")
    return executable


def run_prepared_xmake(directory, arguments, workspace):
    _, environment = xmake_environment(directory)
    Path(environment["XMAKE_CONFIGDIR"]).mkdir(parents=True, exist_ok=True)
    return subprocess.run([xmake_executable(environment), *arguments], cwd=workspace, env=environment,
                          check=False).returncode
