"""Locate integration files in an installed distribution or source checkout."""

import tomllib
from importlib.metadata import PackageNotFoundError, distribution, version
from pathlib import Path

from .windows import SetupError


def package_version():
    manifest = resource_root() / "pyproject.toml"
    if manifest.is_file():
        with manifest.open("rb") as stream:
            return tomllib.load(stream)["project"]["version"]
    return version("almond-build")


def resource_root():
    checkout = Path(__file__).resolve().parents[2]
    manifest = Path("config/windows-tools.json")
    if (checkout / manifest).is_file() and (checkout / "conan/almond-build/conanfile.py").is_file():
        return checkout
    try:
        installed = distribution("almond-build")
    except PackageNotFoundError as error:
        raise SetupError("Almond Build integration resources are missing. Reinstall almond-build.") from error
    for entry in installed.files or ():
        if entry.as_posix().endswith(f"share/almond-build/{manifest.as_posix()}"):
            path = Path(installed.locate_file(entry)).resolve()
            if path.is_file():
                return path.parents[1]
    raise SetupError("The installed almond-build distribution has no integration manifest.")
