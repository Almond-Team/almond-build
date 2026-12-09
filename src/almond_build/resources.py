"""Locate integration resources used by the checkout qualification tools."""

from pathlib import Path

from almond_build.integrations.windows import SetupError


TOOLS_MANIFEST = Path("config/windows-tools.json")


def resource_root():
    checkout = Path(__file__).resolve().parents[2]
    if ((checkout / "resources" / TOOLS_MANIFEST).is_file()
            and (checkout / "conan/almond-build/conanfile.py").is_file()):
        return checkout
    raise SetupError("Almond Build integration resources are missing from the source checkout.")


def asset_root():
    """Locate the configuration, quality presets and generation templates."""
    return resource_root() / "resources"
