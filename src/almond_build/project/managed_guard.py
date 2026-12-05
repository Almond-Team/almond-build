"""Verify the managed file set. Also shipped with projects for native entry points."""

import argparse
import hashlib
import json
import sys
import tomllib
from pathlib import Path, PurePosixPath


INVENTORY = ".almond/generated.json"
MODEL = ".almond/model.json"
SELECTION = "almond-managed.json"


def managed_path(root, relative):
    path = PurePosixPath(relative)
    if path.is_absolute() or path.as_posix() != relative or path.as_posix() == "." or ".." in path.parts:
        raise ValueError(f"Invalid managed path: {relative}")
    if any(char in relative for char in "\\:"):
        raise ValueError(f"Invalid managed path: {relative}")
    candidate = root.joinpath(*path.parts)
    if candidate.resolve() != candidate:
        raise ValueError(f"Managed path must not use a symbolic link: {relative}")
    return candidate


def content(path):
    return path.read_text(encoding="utf-8")


def digest(text):
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def inventory(root):
    path = managed_path(root, INVENTORY)
    if not path.is_file():
        return None
    data = json.loads(content(path))
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("outputs"), dict):
        raise ValueError(f"Invalid generated inventory {INVENTORY}")
    outputs = data["outputs"]
    if INVENTORY in outputs or "almond.toml" in outputs or MODEL not in outputs:
        raise ValueError(f"Invalid ownership in {INVENTORY}")
    for relative, expected in outputs.items():
        managed_path(root, relative)
        if not isinstance(expected, str) or len(expected) != 64:
            raise ValueError(f"Invalid digest for {relative} in {INVENTORY}")
    return data


def current_digest(root, relative):
    path = managed_path(root, relative)
    if path.exists() and not path.is_file():
        raise ValueError(f"Expected a file at managed path {relative}")
    return digest(content(path)) if path.is_file() else None


def manifest_state(source):
    document = tomllib.loads(source)
    profiles = document.get("profiles", {})
    if not isinstance(profiles, dict) or any(not isinstance(row, dict) for row in profiles.values()):
        raise ValueError("Invalid managed profiles")
    labels = {key: row.pop("ide_name") for key, row in profiles.items() if "ide_name" in row}
    return {"manifest": digest(source), "manifest_ide_names": labels,
            "build_manifest": digest(json.dumps(document, ensure_ascii=False))}


def manifest_matches(current, recorded):
    return (current["manifest"] == recorded.get("manifest")
            or (current["manifest_ide_names"] != recorded.get("manifest_ide_names")
                and current["build_manifest"] == recorded.get("build_manifest")))


def _current_manifest_matches(root, recorded):
    path = managed_path(root, "almond.toml")
    if not path.is_file():
        return False
    source = content(path)
    if digest(source) == recorded.get("manifest"):
        return True
    try:
        return "build_manifest" in recorded and manifest_matches(manifest_state(source), recorded)
    except (TypeError, ValueError):
        return False


def verify_generated(root):
    root = Path(root).resolve()
    recorded = inventory(root)
    if recorded is None:
        raise ValueError(f"Missing generated inventory {INVENTORY}. Run almond project generate.")
    stale = [relative for relative, expected in recorded["outputs"].items()
             if current_digest(root, relative) != expected or not expected]
    if not _current_manifest_matches(root, recorded):
        stale.insert(0, "almond.toml")
    if stale:
        raise ValueError(f"Stale generated project: {', '.join(stale)}. Run almond project generate.")
    return digest(content(managed_path(root, INVENTORY)))


def verify_prepared(root, selection, expected=None):
    root = Path(root).resolve()
    digest_of_files = verify_generated(root)
    if not selection.is_file():
        raise ValueError(f"Missing Conan metadata {selection}. Run almond build configure.")
    prepared = json.loads(content(selection))
    if prepared.get("generated") != digest_of_files:
        raise ValueError("Stale Conan metadata for this manifest. Run almond build configure.")
    if prepared.get("lock") != current_digest(root, "conan.lock"):
        raise ValueError("Stale Conan metadata for conan.lock. Prepare the selected profile again.")
    inputs = prepared.get("inputs", {})
    required = {"almond-deps.json", "almond-toolchain.json", "almond-bazel.json"}
    if not required <= inputs.keys():
        raise ValueError("Incomplete Conan metadata inventory. Run almond build configure.")
    stale = [name for name, value in inputs.items() if current_digest(selection.parent.resolve(), name) != value]
    if stale:
        raise ValueError(f"Conan metadata changed: {', '.join(stale)}. Run almond build configure.")
    actual = prepared["configuration"]
    if expected:
        mismatches = [f"{key}: expected {value!r}, found {actual.get(key)!r}" for key, value in expected.items()
                      if actual.get(key) != value]
        if mismatches:
            raise ValueError("Conan configuration mismatch: " + "; ".join(mismatches) +
                             ". Run almond build configure.")
    return prepared


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--prepared", type=Path)
    parser.add_argument("--backend", choices=("xmake", "bazel"))
    args = parser.parse_args(argv)
    try:
        if args.prepared is None:
            print(verify_generated(args.root))
        else:
            expected = {"backend": args.backend} if args.backend else None
            print(verify_prepared(args.root, args.prepared, expected)["generated"])
    except (OSError, ValueError) as error:
        print(f"almond native: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
