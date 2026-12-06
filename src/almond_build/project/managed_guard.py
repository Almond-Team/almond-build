"""Verify the managed file set. Also shipped with projects for native entry points."""

import argparse
import hashlib
import json
import runpy
import sys
import tomllib
from pathlib import Path, PurePosixPath


INVENTORY = ".almond/generated.json"
MODEL = ".almond/model.json"
SELECTION = "almond-managed.json"
EXTENSION_LOCATIONS = "manifest_extension_locations"
TOOL_SETTINGS = "manifest_tool_settings"
LAUNCH_ENV = "manifest_launch_env"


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
    if {INVENTORY, "almond.toml", "almond.local.toml"} & outputs.keys() or MODEL not in outputs:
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


def separate_launch_environment(document):
    """Return the model used by builders and the environment selected only at launch."""
    launches = document.get("launch")
    if not isinstance(launches, dict):
        return document, {}
    environment = {name: row["env"] for name, row in launches.items() if isinstance(row, dict) and "env" in row}
    portable = {name: {key: value for key, value in row.items() if key != "env"} if name in environment else row
                for name, row in launches.items()}
    return {**document, "launch": portable}, environment


def manifest_state(source, *, extensions=True, settings=True):
    document = tomllib.loads(source)
    profiles = document.get("profiles", {})
    if not isinstance(profiles, dict) or any(not isinstance(row, dict) for row in profiles.values()):
        raise ValueError("Invalid managed profiles")
    labels = {key: row.pop("ide_name") for key, row in profiles.items() if "ide_name" in row}
    state = {"manifest": digest(source), "manifest_ide_names": labels}
    if settings:
        if __package__:
            from .tool_settings import split_settings
        else:
            split_settings = runpy.run_path(str(Path(__file__).with_name("tool_settings.py")))["split_settings"]
        document, selected = split_settings(document)
        state[TOOL_SETTINGS] = digest(json.dumps({key: value for key, (_, value) in selected.items()},
                                                 ensure_ascii=False, sort_keys=True))
    if extensions:
        if __package__:
            from .managed_model import extension_declarations
        else:
            # Conan uses run_path and does not add the project's .almond to sys.path.
            extension_declarations = runpy.run_path(str(Path(__file__).with_name("managed_model.py")))[
                "extension_declarations"
            ]
        declarations = extension_declarations(document)
        document.pop("extensions", None)
        for backend in ("xmake", "bazel", "conan"):
            if backend in document:
                document[backend].pop("extensions", None)
                if not document[backend]:
                    del document[backend]
        if declarations:
            document["extensions"] = {name: row for name, (_, row) in declarations.items()}
        state[EXTENSION_LOCATIONS] = {name: field for name, (field, _) in declarations.items()}
    if document.get("schema") == 2:
        document, environment = separate_launch_environment(document)
        state[LAUNCH_ENV] = digest(json.dumps(environment, ensure_ascii=False, sort_keys=True))
    state["build_manifest"] = digest(json.dumps(document, ensure_ascii=False, sort_keys=extensions))
    return state


def manifest_matches(current, recorded):
    return (current["manifest"] == recorded.get("manifest")
            or (any(current.get(field) != recorded.get(field)
                    for field in ("manifest_ide_names", EXTENSION_LOCATIONS, TOOL_SETTINGS, LAUNCH_ENV))
                and current["build_manifest"] == recorded.get("build_manifest")))


def _current_manifest_matches(root, recorded):
    path = managed_path(root, "almond.toml")
    if not path.is_file():
        return False
    source = content(path)
    if digest(source) == recorded.get("manifest"):
        return True
    try:
        return "build_manifest" in recorded and manifest_matches(
            manifest_state(source, extensions=EXTENSION_LOCATIONS in recorded, settings=TOOL_SETTINGS in recorded),
            recorded,
        )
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
    if EXTENSION_LOCATIONS not in recorded:
        return digest(content(managed_path(root, INVENTORY)))
    build = {key: recorded[key] for key in ("schema", "generator", "build_manifest", "outputs")}
    return digest(json.dumps(build, sort_keys=True))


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
