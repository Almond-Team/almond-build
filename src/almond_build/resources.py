"""Locate integration files in an installed distribution or source checkout."""

import tomllib
from importlib.metadata import PackageNotFoundError, distribution, version
from pathlib import Path

from almond_build.integrations.windows import SetupError


TOOLS_MANIFEST = Path("config/windows-tools.json")


def _checkout_root():
    checkout = Path(__file__).resolve().parents[2]
    if ((checkout / "resources" / TOOLS_MANIFEST).is_file()
            and (checkout / "conan/almond-build/conanfile.py").is_file()):
        return checkout
    return None


def package_version():
    manifest = resource_root() / "pyproject.toml"
    if manifest.is_file():
        with manifest.open("rb") as stream:
            return tomllib.load(stream)["project"]["version"]
    return version("almond-build")


def resource_root():
    checkout = _checkout_root()
    if checkout is not None:
        return checkout
    try:
        installed = distribution("almond-build")
    except PackageNotFoundError as error:
        raise SetupError("Almond Build integration resources are missing. Reinstall almond-build.") from error
    for entry in installed.files or ():
        if entry.as_posix().endswith(f"share/almond-build/{TOOLS_MANIFEST.as_posix()}"):
            path = Path(installed.locate_file(entry)).resolve()
            if path.is_file():
                return path.parents[1]
    raise SetupError("The installed almond-build distribution has no integration manifest.")


def asset_root():
    """Locate the configuration, quality presets and generation templates."""
    checkout = _checkout_root()
    return checkout / "resources" if checkout is not None else resource_root()
