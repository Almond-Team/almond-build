"""Compatibility entry point for the checkout quality tool."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.quality import QUALITY, clang_tidy, main


if __name__ == "__main__":
    raise SystemExit(main())
