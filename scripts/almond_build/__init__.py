"""Find the checkout package for scripts executed directly from this directory."""

from pathlib import Path

_checkout_package = Path(__file__).resolve().parents[2] / "src" / "almond_build"
if _checkout_package.is_dir():
    __path__.append(str(_checkout_package))
