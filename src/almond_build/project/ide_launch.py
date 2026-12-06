"""Bind named launch inputs to the projects and profiles of an exported solution."""

import hashlib
import json
import re
from pathlib import Path

from almond_build.integrations.conan_graph import read_json
from almond_build.integrations.configuration import workspace_write_lock
from almond_build.integrations.windows import SetupError
from .project_builder import bazel_output_directory, xmake_output_directory
from .project_launch import prepare_launch, resolve_launch


LAUNCH_RECEIPT = "launch.json"
EXPORT_LINE = re.compile(r"^# Almond Build export: ([\w.-]+)$", flags=re.ASCII)


def launch_digest(launch):
    settings = [launch.name, launch.target, str(launch.directory), list(launch.arguments), launch.environment]
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode("utf-8")).hexdigest()


def launch_profile(project, prepared):
    directory = (xmake_output_directory(project, prepared) if project.backend == "xmake"
                 else bazel_output_directory(project, prepared))
    return {"key": prepared["configuration"]["key"], "output_root": str(directory) if directory else None}


def launch_receipt(project, solution, launch, profiles, preparations, dll_dirs):
    return {
        "schema": 1,
        "solution": solution.relative_to(project.root).as_posix(),
        "backend": project.backend,
        "launch": launch.name,
        "target": launch.target,
        "digest": launch_digest(launch),
        "dll_dirs": [(project.root / path).resolve().as_posix() for path in dll_dirs],
        "profiles": {profile.name: preparations[profile.name]
                     for profile in profiles if not profile.unavailable and launch.target in profile.runnable},
    }


def solution_launch(project, solution, profile):
    path = (project.root / solution).resolve()
    if path.suffix.lower() != ".sln" or not path.is_relative_to(project.root) or not path.is_file():
        raise SetupError(f"Expected a generated .sln in this project: {path}.")
    with path.open(encoding="utf-8-sig") as stream:
        headers = [next(stream, "").rstrip() for _ in range(3)]
    marker = EXPORT_LINE.fullmatch(headers[-1])
    if not marker or not marker[1].startswith(project.backend + "-"):
        raise SetupError(f"{path} is not an export for the project's {project.backend} backend.")
    exports = project.root / "build/rider" / project.backend
    directory = (exports / marker[1]).resolve()
    if directory.parent != exports or not (directory / LAUNCH_RECEIPT).is_file():
        raise SetupError(f"Missing named launch data for {path}. Run almond ide generate with --launch.")
    record = read_json(directory / LAUNCH_RECEIPT)
    if (record.get("schema"), record.get("solution"), record.get("backend")) != (
        1, path.relative_to(project.root).as_posix(), project.backend,
    ):
        raise SetupError(f"The named launch data does not belong to {path}. Regenerate the solution.")
    name, _ = project.profile(profile)
    selected = record["profiles"].get(name)
    if selected is None:
        raise SetupError(f"Launch {record['launch']!r} is unavailable in profile {name} of {path}.")
    launch = resolve_launch(project, name, record["launch"])
    if launch_digest(launch) != record["digest"]:
        raise SetupError(f"Launch {launch.name!r} changed. Regenerate the solution.")
    prepared = project.prepare(name)
    if launch_profile(project, prepared) != selected:
        raise SetupError(f"Profile {name} or its output directory changed. Regenerate the solution.")
    return path, launch, prepared, tuple(Path(item) for item in record["dll_dirs"])


def prepare_solution_launch(project, solution, profile, *, offline, build_missing):
    name, _ = project.profile(profile)
    with workspace_write_lock(project.root / "build/ide-actions" / project.backend / name, timeout=300):
        solution, launch, prepared, directories = solution_launch(project, solution, name)
        command, environment, log = prepare_launch(project, prepared, launch, offline=offline,
                                                   build_missing=build_missing, dll_dirs=directories)
    return solution, launch.directory, command, environment, log
