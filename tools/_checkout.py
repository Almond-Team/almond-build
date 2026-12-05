"""Make the checkout package available to directly executed tools."""

from pathlib import Path
import sys

source = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(source))
