"""Fixture for the GA generator protocol. Emits a fixed integer declaration."""

import argparse
import hashlib
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version="0.1.0")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--target-abi", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    content = args.input.read_bytes()
    abi = args.target_abi.read_bytes()
    value = json.loads(content)["fixture_value"]
    if type(value) is not int or not -(2**31) <= value < 2**31:
        parser.error("fixture_value must be a signed 32-bit integer")
    signature = hashlib.sha256(abi).hexdigest()
    args.output.write_text(f"#pragma once\n"
                           f"inline constexpr int ga_fixture_value = {value};\n"
                           f'inline constexpr char ga_fixture_target[] = "{signature}";\n',
                           encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
