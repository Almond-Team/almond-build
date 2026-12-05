"""Compare, review and apply prospective changes to the workspace Conan lock."""

import hashlib
import json
import os
import re
import shutil
import uuid
from dataclasses import replace
from pathlib import Path

import tomlkit

from almond_build.integrations.configuration import workspace_write_lock, write_text
from almond_build.integrations.conan_graph import package_records, python_requires, read_json, run_logged, write_json
from .managed_generate import generate
from .managed_guard import INVENTORY, inventory
from .project_builder import bzlmod_run
from .project_dependencies import export_integration, merge_locks, option_arguments, profile_rows, project_conan, verify_lock
from .project_templates import bazel_components, xmake_components
from almond_build.integrations.windows import SetupError

DECLARATIONS = "almond-requires.json"
CANDIDATE_ID = re.compile(r"[a-f0-9]{32}\Z")
TRACKED_INPUTS = ("almond.toml", "conanfile.py", "conanfile.txt", DECLARATIONS, "conan.lock",
                  "almond-editables.json", "almond-vendor.json", "MODULE.bazel", "MODULE.bazel.lock",
                  "almond-components.lua", "almond-components.bzl", "almond-packages.MODULE.bazel",
                  "almond-conan.bzl", "xmake.lua", "BUILD.bazel")


def managed_declarations(project):
    if project.manifest:
        original = (project.root / "almond.toml").read_bytes()
        document = tomlkit.parse(original)
        declarations = document.setdefault("dependencies", tomlkit.table())
        return declarations, (document, hashlib.sha256(original).hexdigest())
    if not project.managed_requirements:
        raise SetupError("This recipe owns its declarations. Adopt a recipe that reads "
                         "almond-requires.json with --manage-requirements to modify them.")
    return read_json(project.root / DECLARATIONS), None


def review_inputs(project):
    if not project.manifest:
        return TRACKED_INPUTS
    owned = inventory(project.root)
    if owned is None:
        raise SetupError("Missing managed project inventory. Run almond project generate.")
    return tuple(dict.fromkeys((*TRACKED_INPUTS, INVENTORY, *owned["outputs"])))


def state(root, paths):
    return {path: hashlib.sha256((root / path).read_bytes()).hexdigest() if (root / path).is_file()
            else None for path in paths}


def manifest_digest(root):
    digest = hashlib.sha256()
    skipped = {".git", ".xmake", ".vs", "__pycache__", "build"}
    for location, directories, files in os.walk(root):
        directories[:] = sorted(set(directories) - skipped)
        for name in sorted(set(files) - skipped):
            file = Path(location) / name
            digest.update(file.relative_to(root).as_posix().encode() + b"\0")
            with file.open("rb") as source:
                digest.update(hashlib.file_digest(source, "sha256").digest())
    return digest.hexdigest()


def identity(row):
    return row["context"], row["reference"].split("/", 1)[0]


def resolution_changes(before, after):
    old = {identity(row): row for row in package_records(before)}
    new = {identity(row): row for row in package_records(after)}
    changes = [{"before": old.get(key), "after": new.get(key)}
               for key in sorted(old.keys() | new.keys()) if old.get(key) != new.get(key)]
    changes_pins = any(
        (old[key]["reference"], old[key]["recipe_revision"]) !=
        (new[key]["reference"], new[key]["recipe_revision"])
        for key in old.keys() & new.keys()
    )
    old_python = python_requires(before)
    new_python = python_requires(after)
    changes_pins |= any(ref not in new_python for ref in old_python)
    return {"changes": changes, "python_requires": {"before": old_python, "after": new_python}}, changes_pins


def build_directory(project):
    return project.root / "build/conan/review"


def create_candidate(project, remote, *, declarations=None, manifest_edit=None, update=None, clean=False,
                     local_files=None, expected_inputs=(), imports=None, git_change=None):
    home = build_directory(project)
    identifier = uuid.uuid4().hex
    directory = home / identifier
    directory.mkdir(parents=True)
    recipe = directory / "workspace"
    lock = project.root / "conan.lock"
    if not lock.is_file():
        raise SetupError(f"Missing {lock}. Run almond deps lock create.")
    inputs = tuple(dict.fromkeys((*review_inputs(project), *expected_inputs)))
    before_state = state(project.root, inputs)
    if manifest_edit is not None and before_state["almond.toml"] != manifest_edit[1]:
        raise SetupError("The manifest changed while editing dependencies. Start the operation again.")
    trees = {path: manifest_digest(project.root / path) for path in expected_inputs}
    export_integration(project)
    conan = project_conan(project)
    rows = list(profile_rows(project))
    before_rows = [(name, [*arguments, *option_arguments(project.root)]) for name, arguments in rows]
    original = verify_lock(conan, project.root, lock, before_rows, remote, directory / "before")
    shutil.copytree(project.root, recipe, ignore=ignored_project_files(project.root))
    if manifest_edit is not None:
        write_text(recipe / "almond.toml", manifest_edit[0].as_string())
        generate(recipe)
    elif declarations is not None:
        write_json(recipe / DECLARATIONS, declarations)
    if local_files:
        for path, contents in local_files.items():
            write_text(recipe / path, contents)
    if imports:
        for path, source in imports.items():
            copied = directory / "imports" / path
            shutil.copytree(source, copied, ignore=shutil.ignore_patterns(
                ".git", ".xmake", ".vs", "__pycache__", "build",
            ))
            if manifest_digest(source) != manifest_digest(copied):
                raise SetupError(f"Vendor source changed during import: {source}")
    after_rows = [(name, [*arguments, *option_arguments(recipe)]) for name, arguments in rows]
    candidate = directory / "candidate.lock"
    pin_change = False
    try:
        make_locks(conan, recipe, lock, candidate, after_rows, remote, directory, update=update, clean=clean)
    except SetupError:
        if update is not None:
            raise
        # A compatible graph may exist with different previously locked pins.
        make_locks(conan, recipe, None, candidate, after_rows, remote, directory, clean=clean)
        pin_change = True
    proposed = verify_lock(conan, recipe, candidate, after_rows, remote, directory / "after")
    report = {}
    for name in original:
        row, changed = resolution_changes(original[name], proposed[name])
        report[name] = row
        pin_change |= changed
    if state(project.root, inputs) != before_state:
        raise SetupError("The project changed while resolving the candidate. Start the operation again.")
    changes = dict(local_files or {})
    if manifest_edit is not None:
        generated = inventory(recipe)
        for name in ("almond.toml", *generated["outputs"], INVENTORY):
            if state(recipe, (name,))[name] != before_state.get(name):
                changes[name] = (recipe / name).read_text(encoding="utf-8")
    elif declarations is not None:
        changes[DECLARATIONS] = (recipe / DECLARATIONS).read_text(encoding="utf-8")
        if project.backend == "xmake" and (project.root / "almond-components.lua").is_file():
            changes["almond-components.lua"] = xmake_components(project, declarations)
        if project.backend == "bazel" and (project.root / "almond-components.bzl").is_file():
            changes.update(bazel_components(project, declarations, proposed.values()))
            for name in ("almond-components.bzl", "almond-packages.MODULE.bazel"):
                write_text(recipe / name, changes[name])
            bzlmod_run(replace(project, root=recipe), mode="update", offline=remote == ["--no-remote"])
            bzlmod = recipe / "MODULE.bazel.lock"
            original_bzlmod = project.root / bzlmod.name
            if original_bzlmod.is_file():
                old = read_json(original_bzlmod).get("registryFileHashes", {})
                new = read_json(bzlmod).get("registryFileHashes", {})
                pin_change |= any(new.get(key) != value for key, value in old.items())
            changes[bzlmod.name] = bzlmod.read_text(encoding="utf-8")
    changes["conan.lock"] = candidate.read_text(encoding="utf-8")
    import_hashes = {path: manifest_digest(directory / "imports" / path) for path in imports or ()}
    record = {"id": identifier, "baseline": before_state, "changes": changes, "profiles": report,
              "changes_pins": pin_change, "imports": import_hashes, "input_trees": trees,
              "git_change": git_change}
    write_json(directory / "plan.json", record)
    return record


def ignored_project_files(root):
    def ignored(directory, names):
        if Path(directory).resolve() == root:
            excluded = {"build", ".git", ".xmake", ".vs", ".venv", "graphify-out",
                        "bazel-bin", "bazel-out", "bazel-testlogs", f"bazel-{root.name}"}
            return set(names) & excluded
        return {name for name in names if name in {".git", "__pycache__"}}
    return ignored


def make_locks(conan, recipe, lock, output, rows, remote, directory, *, update=None, clean=False):
    stage = directory / ("locked" if lock else "unlocked")
    stage.mkdir(exist_ok=True)
    lock_input = ["--lockfile", lock, "--lockfile-partial"] if lock else ["--lockfile="]
    if update:
        if lock and update != "*":
            unlocked = stage / "selected.lock"
            conan.run("lock", "remove", "--requires", f"{update}/*", "--build-requires", f"{update}/*",
                      "--lockfile", lock, "--lockfile-out", unlocked, log=stage / "unlock.log")
            lock_input = ["--lockfile", unlocked, "--lockfile-partial"]
        else:
            lock_input = ["--lockfile="]
    if clean:
        lock_input.append("--lockfile-clean")
    if update and remote != ["--no-remote"]:
        lock_input.append(f"--update={update}")
    files = []
    for name, arguments in rows:
        staged = stage / f"{name}.lock"
        conan.run("lock", "create", recipe, *arguments, *remote, *lock_input, "--lockfile-out", staged,
                  log=stage / f"{name}.log")
        files.append(staged)
    merge_locks(conan, files, output, stage / "merge.log")


def apply_candidate(project, identifier):
    if not CANDIDATE_ID.fullmatch(identifier):
        raise SetupError("Expected a candidate ID from a dependency update report.")
    directory = build_directory(project)
    record = read_json(directory / identifier / "plan.json")
    with workspace_write_lock(directory, "Another process is applying a dependency change."):
        journal = directory / "recovery.json"
        if journal.is_file():
            stored = read_json(journal)
            restore_gitlink(project.root, stored.get("git_change"))
            restore(project.root, stored["files"])
            restore_imports(project.root, directory / stored["id"] / "imports", stored["imports"])
            journal.unlink()
        if state(project.root, record["baseline"]) != record["baseline"]:
            raise SetupError("This candidate is stale. The active lock, declarations or source files changed.")
        if any(manifest_digest(project.root / name) != checksum
               for name, checksum in record.get("input_trees", {}).items()):
            raise SetupError("This candidate is stale. A vendor source tree changed after review.")
        changed = validate_targets(project.root, record["changes"])
        originals = {name: (project.root / name).read_bytes().hex() if (project.root / name).is_file()
                     else None for name in changed}
        imports = record.get("imports", {})
        git_change = record.get("git_change")
        if git_change:
            path = checked_submodule(project.root, git_change)
        imported = directory / identifier / "imports"
        for name in validate_targets(project.root, imports):
            if (project.root / name).exists() or not (imported / name).is_dir():
                raise SetupError(f"Vendor import target changed or its staged directory is missing: {name}")
            if isinstance(imports, dict) and manifest_digest(imported / name) != imports[name]:
                raise SetupError(f"Staged vendor source changed after review: {name}")
        write_json(journal, {"id": identifier, "imports": list(imports), "files": originals, "git_change": git_change})
        try:
            for name in imports:
                target = project.root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(imported / name, target)
            for name in changed:
                write_text(project.root / name, record["changes"][name])
            if git_change:
                git_checkout(project.root, path, git_change["new"])
        except (OSError, SetupError):
            restore_gitlink(project.root, git_change)
            restore(project.root, originals)
            restore_imports(project.root, imported, imports)
            journal.unlink()
            raise
        journal.unlink()


def validate_targets(root, changes):
    for name in changes:
        path = (root / name).resolve()
        if path == root or not path.is_relative_to(root):
            raise SetupError(f"Candidate path must stay in the project: {name}")
    return changes


def restore(root, originals):
    for name in validate_targets(root, originals):
        path = root / name
        content = originals[name]
        if content is None:
            path.unlink(missing_ok=True)
        else:
            write_text(path, bytes.fromhex(content).decode("utf-8"))


def restore_imports(root, staged, imports):
    for name in validate_targets(root, imports):
        target = root / name
        origin = staged / name
        if target.is_dir() and not origin.exists():
            os.replace(target, origin)


def git_output(root, *arguments):
    return run_logged(["git", "-C", root, *arguments], log=None).stdout.strip()


def checked_submodule(root, change):
    relative = change["path"]
    validate_targets(root, (relative,))
    path = root / relative
    entry = git_output(root, "ls-files", "--stage", "--", relative).partition("\t")[0].split()
    if entry != ["160000", change["old"], "0"] or git_output(path, "rev-parse", "HEAD") != change["old"]:
        raise SetupError(f"The editable checkout or gitlink changed after review: {path}")
    if git_output(path, "status", "--porcelain"):
        raise SetupError(f"Local changes prevent updating the editable checkout: {path}")
    return path


def git_checkout(root, path, commit):
    if not re.fullmatch(r"[a-f0-9]{40,64}", commit):
        raise SetupError("Expected a complete Git commit ID.")
    git_output(path, "checkout", "--detach", commit)
    git_output(root, "add", "--", path.relative_to(root))


def restore_gitlink(root, change):
    if not change:
        return
    relative = change["path"]
    validate_targets(root, (relative,))
    path = root / relative
    actual = git_output(path, "rev-parse", "HEAD")
    if actual == change["new"] and not git_output(path, "status", "--porcelain"):
        git_checkout(root, path, change["old"])
    elif actual != change["old"]:
        raise SetupError(f"Restore the reviewed Git commit before recovering {path}.")
