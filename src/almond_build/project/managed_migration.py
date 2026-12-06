"""Review and apply explicit ownership transfers for existing projects."""

import hashlib
import re
import tomllib

from almond_build.integrations.configuration import workspace_write_lock, write_text
from almond_build.integrations.conan_graph import read_json, write_json
from .managed_generate import _generate, check_bazel_build_names, generated_files, json_text, native_build_file
from .managed_guard import INVENTORY, current_digest, digest, managed_path
from .managed_model import parse_model
from .tool_settings import read_local_settings
from almond_build.integrations.windows import SetupError


IDENTIFIER = re.compile(r"[0-9a-f]{24}\Z")


def snapshot(root, paths):
    results = {}
    for name in paths:
        path = managed_path(root, name)
        if path.exists() and not path.is_file():
            raise SetupError(f"Migration path is not a file: {name}")
        results[name] = path.read_bytes().hex() if path.is_file() else None
    return results


def restore(root, before):
    for name, value in before.items():
        path = managed_path(root, name)
        if value is None:
            path.unlink(missing_ok=True)
        else:
            write_text(path, bytes.fromhex(value).decode("utf-8"))


def migration_plan(root, candidate):
    read_local_settings(root)
    if managed_path(root, INVENTORY).exists():
        raise SetupError("This project already has a managed inventory. Run almond project generate.")
    manifest = candidate.read_text(encoding="utf-8")
    model = parse_model(root, tomllib.loads(manifest))
    files = generated_files(root, model)
    check_bazel_build_names(root, files)
    conflicts = sorted({row["path"] for row in model["extensions"].values()} & files.keys())
    if conflicts:
        raise SetupError("Move handwritten extensions outside managed output paths: " + ", ".join(conflicts))
    tracked = sorted({*files, INVENTORY, "almond.toml", "conan.lock", "MODULE.bazel.lock", ".gitignore"})
    before = snapshot(root, tracked)
    signature = json_text({"manifest": digest(manifest), "before": before,
                           "files": {name: digest(value) for name, value in files.items()}})
    identifier = hashlib.sha256(signature.encode()).hexdigest()[:24]
    return manifest, files, before, identifier


def migrate(root, candidate, confirmed=None, *, finish=None):
    if confirmed is None:
        _, files, before, identifier = migration_plan(root, candidate)
        return {
            "candidate": identifier,
            "replace": sorted(name for name in files if before[name] is not None),
            "create": sorted(name for name in files if before[name] is None),
            "manifest": "almond.toml",
        }
    if not IDENTIFIER.fullmatch(confirmed):
        raise SetupError("Expected the candidate ID from the migration preview.")
    if native_build_file(root / "BUILD"):
        migration_plan(root, candidate)
    with workspace_write_lock(root / "build/conan/review"):
        manifest, files, before, identifier = migration_plan(root, candidate)
        if identifier != confirmed:
            raise SetupError("Migration inputs changed. Review the migration again.")
        recovery = root / "build/managed-migration" / f"{identifier}.json"
        write_json(recovery, {"before": before})
        try:
            write_text(root / "almond.toml", manifest)
            # The reviewed preview explicitly authorizes ownership of these paths.
            owned = {name: current_digest(root, name) or digest(value) for name, value in files.items()}
            write_text(root / INVENTORY, json_text({"schema": 1, "manifest": digest(manifest), "outputs": owned}))
            _generate(root, check=False, restore=True)
            if finish:
                finish()
            write_json(recovery, {"before": before, "after": snapshot(root, before)})
        except (OSError, ValueError, SetupError):
            restore(root, before)
            recovery.unlink(missing_ok=True)
            raise
    return {"applied": identifier}


def rollback(root, identifier):
    if not IDENTIFIER.fullmatch(identifier):
        raise SetupError("Expected the applied migration's candidate ID.")
    with workspace_write_lock(root / "build/conan/review"):
        recovery = root / "build/managed-migration" / f"{identifier}.json"
        if not recovery.is_file():
            raise SetupError(f"No recorded migration {identifier}.")
        record = read_json(recovery)
        if snapshot(root, record["before"]) != record.get("after"):
            raise SetupError("Files changed since the migration. Review those changes before restoring it.")
        restore(root, record["before"])
        recovery.unlink()
    return {"rolled_back": identifier}
