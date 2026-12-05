"""Run a qualification driver from a retained checkout entry point."""

from pathlib import Path
import runpy
import sys


def run(name):
    directory = Path(__file__).resolve().parent / "qualification"
    sys.path.insert(0, str(directory))
    runpy.run_path(str(directory / name), run_name="__main__")
