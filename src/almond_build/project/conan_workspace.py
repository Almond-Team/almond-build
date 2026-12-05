"""Enable Git submodules as Conan editables in one checkout's local cache."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from almond_build.integrations.conan_graph import Conan, read_json, run_logged
from almond_build.integrations.windows import SetupError

REFERENCE = re.compile(r"[\w.+-]+/[\w.+-]+(?:@[\w.+-]+/[\w.+-]+)?", re.ASCII)


def workspace_conan(root):
    return Conan(root / "build/conan-home", xmake_root=root / "build/xmake-global")


def git(root, *arguments):
    return run_logged(["git", "-C", root, *arguments], None).stdout.strip()


def mappings(root, manifest):
    if Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise SetupError(f"Expected a Git checkout root: {root}")
    entries = read_json(manifest)
    if not isinstance(entries, dict) or not entries:
        raise SetupError("The editable manifest must map Conan references to submodule paths.")
    result = {}
    for ref, entry in entries.items():
        if not REFERENCE.fullmatch(ref) or not isinstance(entry, str):
            raise SetupError(f"Expected an exact Conan reference and submodule path: {ref}")
        relative = Path(entry)
        source = (root / relative).resolve()
        if relative.is_absolute() or source == root or not source.is_relative_to(root):
            raise SetupError(f"Submodule path must be inside the workspace: {entry}")
        key = hashlib.sha256(ref.encode()).hexdigest()[:12]
        result[ref] = {
            "path": str(source / "conanfile.py"),
            "output_folder": str(root / "build/editable" / key),
        }
    return result


def configure(action, root, manifest):
    root = root.resolve(strict=True)
    expected = mappings(root, manifest)
    conan = workspace_conan(root)
    active = conan.editables()
    for ref, entry in expected.items():
        if ref in active and active[ref] != entry:
            raise SetupError(f"{ref} is already registered with a different path or output: {active[ref]}")
        if action == "enable":
            recipe = Path(entry["path"])
            relative = recipe.parent.relative_to(root).as_posix()
            gitlink = git(root, "ls-files", "--stage", "-z", "--", relative)
            if not gitlink.startswith("160000 ") or gitlink.split("\t", 1)[-1] != relative + "\0":
                raise SetupError(f"{relative} is not a Git submodule registered in {root}.")
            if (not recipe.is_file()
                    or Path(git(recipe.parent, "rev-parse", "--show-toplevel")).resolve() != recipe.parent):
                raise SetupError(f"Initialize the submodule containing {recipe}.")

    if action == "enable":
        added = []
        try:
            for ref, entry in expected.items():
                if ref not in active:
                    conan.run("editable", "add", entry["path"], "--ref", ref,
                              "-of", entry["output_folder"], "--no-remote")
                    added.append(ref)
        except (OSError, SetupError):
            for ref in reversed(added):
                conan.run("editable", "remove", f"--refs={ref}")
            raise
    elif action == "disable":
        for ref in expected.keys() & active.keys():
            conan.run("editable", "remove", f"--refs={ref}")

    return {"conan_home": str(conan.home), "editables": conan.editables()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("enable", "disable", "status"))
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--manifest", type=Path, help="Defaults to almond-editables.json in the workspace")
    args = parser.parse_args()
    try:
        result = configure(args.action, args.workspace, args.manifest or args.workspace / "almond-editables.json")
    except (SetupError, OSError, ValueError) as error:
        print(f"conan_workspace: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    sys.exit(main())
