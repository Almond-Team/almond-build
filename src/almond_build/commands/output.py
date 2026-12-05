"""Render machine-readable command output."""

import json


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))
