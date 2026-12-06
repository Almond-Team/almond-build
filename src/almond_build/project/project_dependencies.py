"""Resolve the workspace's locked graph with explicit profiles and a local Conan cache."""

import json
import tempfile
import tomllib
from pathlib import Path

from almond_build.integrations.configuration import write_text
from almond_build.integrations.conan_graph import Conan, graph_error, profiles
from .managed_model import MANIFEST_SCHEMAS
from almond_build.resources import resource_root
from almond_build.integrations.windows import SetupError


def project_conan(project):
    return Conan(project.root / "build/conan-home", xmake_root=project.root / "build/xmake-global")


def export_recipe(conan, recipe, log):
    result = conan.run("export", recipe, "--no-remote", "--format=json", log=log)
    return json.loads(result.stdout)["reference"]


def export_integration(project):
    directory = project.root / "build/conan/logs"
    return export_recipe(project_conan(project), resource_root() / "conan/almond-build", directory / "integration.log")


def vendor_records(root):
    path = root / "almond-vendor.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def sync_vendor(project, name=None):
    rows = vendor_records(project.root)
    if name and name not in rows:
        raise SetupError(f"Unknown vendor dependency {name!r}.")
    conan = project_conan(project)
    directory = project.root / "build/conan/logs/vendor"
    exported = []
    for identifier, row in rows.items():
        if name and identifier != name:
            continue
        path = (project.root / row["path"]).resolve()
        if path == project.root or not path.is_relative_to(project.root):
            raise SetupError(f"Vendor path must stay in the project: {path}")
        if not (path / "conanfile.py").is_file():
            raise SetupError(f"Missing pinned vendor recipe at {path / 'conanfile.py'}.")
        reference = export_recipe(conan, path, directory / "sync.log")
        if reference != row["reference"]:
            raise SetupError(f"Vendor source {path} exported {reference}, expected {row['reference']}. "
                             f"Run almond deps vendor update {identifier}.")
        exported.append(reference)
    return exported


def selected_remote(project, offline, remote=None):
    if offline or remote:
        return remote
    field = "conan.default_remote"
    configured = project.tools.select(field)
    if configured is None:
        return None
    registered = json.loads(project_conan(project).run("remote", "list", "--format=json").stdout)
    source = project.tools.sources[field]
    match = next((entry for entry in registered if entry["name"] == configured), None)
    if match is None:
        raise SetupError(f"{source}: {field}: Conan remote {configured!r} is not registered in the project "
                         "Conan home. Run almond deps remote list.")
    if not match["enabled"]:
        raise SetupError(f"{source}: {field}: Conan remote {configured!r} is disabled in the project Conan home.")
    return configured


def remote_arguments(offline, remote=None, *, project=None):
    if offline:
        return ["--no-remote"]
    if project is not None:
        remote = selected_remote(project, offline, remote)
    return ["--remote", remote] if remote else []


def option_arguments(root):
    manifest = root / "almond.toml"
    if manifest.is_file():
        document = tomllib.loads(manifest.read_text(encoding="utf-8"))
        if document.get("schema") in MANIFEST_SCHEMAS:
            options = document.get("dependencies", {}).get("options", {})
            return [arg for key, value in sorted(options.items()) for arg in ("-o:h", f"{key}={value}")]
    declaration = root / "almond-requires.json"
    if not declaration.is_file():
        return []
    options = json.loads(declaration.read_text(encoding="utf-8")).get("options", {})
    return [arg for key, value in sorted(options.items()) for arg in ("-o:h", f"{key}={value}")]


def profile_rows(project):
    for name in project.profiles:
        prepared = project.prepare(name)
        directory = Path(prepared["profiles"]["directory"])
        yield name, profiles(directory)


def verify_lock(conan, recipe, lock, rows, remote, log_dir):
    reports = {}
    for name, profile_args in rows:
        report_path = log_dir / f"{name}.json"
        report = conan.graph(recipe, [*profile_args, *remote, "--lockfile", lock], report_path)
        if error := graph_error(report):
            raise SetupError(f"Conan graph failed for profile {name}: {error}. Report: {report_path}")
        reports[name] = report
    return reports


def merge_locks(conan, inputs, output, log):
    if len(inputs) == 1:
        write_text(output, inputs[0].read_text(encoding="utf-8"))
    else:
        arguments = [argument for path in inputs for argument in ("--lockfile", path)]
        conan.run("lock", "merge", *arguments, "--lockfile-out", output, log=log)


def create_lock(project, *, offline=False, remote_name=None):
    export_integration(project)
    sync_vendor(project)
    conan = project_conan(project)
    lock = project.root / "conan.lock"
    log_dir = project.root / "build/conan/logs/lock"
    remote = remote_arguments(offline, remote_name)
    rows = [(name, [*arguments, *option_arguments(project.root)]) for name, arguments in profile_rows(project)]
    if lock.is_file():
        verify_lock(conan, project.root, lock, rows, remote, log_dir)
        return lock
    log_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="create-", dir=log_dir) as temporary:
        work = Path(temporary)
        inputs = []
        for name, profile_args in rows:
            staged = work / f"{name}.lock"
            conan.run("lock", "create", project.root, *profile_args, *remote, "--lockfile=",
                      "--lockfile-out", staged, log=log_dir / f"{name}.log")
            inputs.append(staged)
        candidate = work / "merged.lock"
        merge_locks(conan, inputs, candidate, log_dir / "merge.log")
        verify_lock(conan, project.root, candidate, rows, remote, log_dir)
        write_text(lock, candidate.read_text(encoding="utf-8"))
    return lock
