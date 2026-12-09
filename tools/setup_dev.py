"""Prepare the local Conan environment for qualification tools."""

import json
import os
from pathlib import Path
import subprocess
import sys
import venv


def filter_windows_path():
    # ensurepip and pip resolve every PATH entry when checking script locations.
    # Keep unresolved junctions from interrupting installation into this venv.
    if os.name != "nt" or "PATH" not in os.environ:
        return
    available = []
    for entry in os.environ["PATH"].split(os.pathsep):
        try:
            Path(entry.strip('"')).resolve()
        except (OSError, RuntimeError):
            continue
        available.append(entry)
    os.environ["PATH"] = os.pathsep.join(available)


def check_environment(environment, python):
    recovery = f"Move {environment} aside and rerun with the intended Python."
    if not (environment / "pyvenv.cfg").is_file() or not python.is_file():
        raise ValueError(f"Incomplete virtual environment at {environment}. {recovery}")
    probe = (
        "import importlib.util, json, sys; "
        "print(json.dumps([sys.prefix, *sys.version_info[:2], importlib.util.find_spec('pip') is not None]))"
    )
    try:
        result = subprocess.run(
            [python, "-I", "-c", probe],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        prefix, major, minor, has_pip = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise ValueError(f"Cannot use the interpreter at {python}. {recovery}") from error
    if Path(prefix).resolve() != environment or (major, minor) != sys.version_info[:2]:
        selected = f"{sys.version_info.major}.{sys.version_info.minor}"
        raise ValueError(f"{environment} uses Python {major}.{minor}, selected Python is {selected}. {recovery}")
    if not has_pip:
        subprocess.run([python, "-I", "-m", "ensurepip", "--default-pip"], check=True)


def main():
    if sys.version_info < (3, 11):
        print("setup_dev: Python 3.11 or newer is required.", file=sys.stderr)
        return 1

    root = Path(__file__).resolve().parents[1]
    environment = root / ".venv"
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    try:
        if environment.resolve() != environment:
            raise ValueError(f"{environment} redirects to another path. Select a local directory for the venv.")
        filter_windows_path()
        if environment.exists():
            check_environment(environment, python)
        else:
            venv.EnvBuilder(with_pip=True).create(environment)

        manifest = root / "resources/config/windows-tools.json"
        conan = json.loads(manifest.read_text(encoding="utf-8"))["tools"]["conan"]["version"]
        subprocess.run([python, "-I", "-m", "pip", "install", f"conan=={conan}"], check=True)
        subprocess.run([python, "-I", "-m", "pip", "check"], check=True)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"setup_dev: {error}", file=sys.stderr)
        return 1
    print(f"Conan environment Python: {python}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
