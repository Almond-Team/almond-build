"""Resolve launch settings for both the command line and generated solutions."""

import json
import os
from dataclasses import dataclass
from pathlib import Path

from almond_build.integrations.bazel_ide import input_path, runfiles_directories
from almond_build.integrations.conan_graph import run_logged
from .managed_model import resolve_model
from .project_builder import bazel_run, xmake_run
from almond_build.integrations.windows import SetupError
from almond_build.integrations.xmake_config import xmake_environment


XMAKE_LAUNCH_INFO = """
import("core.project.config")
import("core.project.project")
import("core.base.json")
import("private.action.run.runenvs")
config.load()
local target = assert(project.target((...)))
local add, set = runenvs.make(target)
print(json.encode({file = path.absolute(target:targetfile()), add = add, set = set}))
"""
BAZEL_LAUNCH_INFO = (
    'json.encode({"file": providers(target)["DefaultInfo"].files_to_run.executable.path, '
    '"dlls": [f.path for f in providers(target)["DefaultInfo"].default_runfiles.files.to_list() '
    'if f.extension.lower() == "dll"]})'
)


@dataclass(frozen=True)
class Launch:
    name: str
    target: str
    directory: Path
    arguments: tuple[str, ...]


def project_directory(project, path, field):
    directory = (project.root / path).resolve()
    if not directory.is_relative_to(project.root):
        raise SetupError(f"{field} must stay inside the project: {directory}")
    return directory


def resolve_launch(project, profile, name, *, manual=False):
    if name is None:
        return None
    if manual:
        raise SetupError("--launch cannot be combined with --target, --working-dir or explicit run arguments.")
    model = project.manifest or {}
    launch = model.get("launch", {}).get(name)
    if launch is None:
        raise SetupError(f"Unknown launch {name!r}. Declare it in [launch.{name}] in a schema 2 almond.toml.")
    target = launch["target"]
    selected = resolve_model(model, profile, project.backend)["targets"].get(target)
    if selected is None or selected["kind"] not in {"executable", "test"}:
        raise SetupError(f"Launch {name!r} requires a runnable target: {target} ({project.backend}/{profile}).")
    directory = project_directory(project, launch["working_dir"], f"launch.{name}.working_dir")
    if not directory.is_dir():
        raise SetupError(f"Launch {name!r} working directory does not exist: {directory}")
    return Launch(name, target, directory, tuple(launch["args"]))


def xmake_launch_info(project, metadata, native):
    result = xmake_run(project, metadata, "lua", ("-c", XMAKE_LAUNCH_INFO, native), log=False)
    info = json.loads(result.stdout.strip().splitlines()[-1])
    toolchain, environment = xmake_environment(metadata)
    for name, values in info["add"].items():
        name = name.upper()
        if name == "PATH":
            prepend_runtime_paths(environment, values)
        else:
            environment[name] = os.pathsep.join(value for value in (*values, environment.get(name)) if value)
    for name, values in info["set"].items():
        environment[name.upper()] = os.pathsep.join(values)
    prepend_runtime_paths(environment, toolchain.get("runtime_dirs", ()))
    return Path(info["file"]), environment


def bazel_launch_info(project, prepared, metadata, native, *, offline):
    result = bazel_run(project, prepared, metadata, "cquery",
                       (native, "--output=starlark", f"--starlark:expr={BAZEL_LAUNCH_INFO}"), offline=offline)
    info = json.loads(result.stdout)
    result = bazel_run(project, prepared, metadata, "info", offline=offline)
    locations = dict(line.split(": ", 1) for line in result.stdout.splitlines() if ": " in line)
    execution_root, output_base = Path(locations["execution_root"]), Path(locations["output_base"])
    executable = input_path(info["file"], project.root, execution_root)
    runtime = prepared["configuration"].get("diagnostic", {}).get("runtime_dirs", ())
    environment = {**os.environ, **bazel_runfiles_environment(executable)}
    prepend_runtime_paths(environment, (*runtime, *runfiles_directories(info["dlls"], project.root,
                                                                        execution_root, output_base)))
    return executable, environment


def prepend_runtime_paths(environment, directories):
    if directories:
        paths = [*map(str, directories), *environment.get("PATH", "").split(os.pathsep)]
        environment["PATH"] = os.pathsep.join(dict.fromkeys(path for path in paths if path))


def bazel_runfiles_environment(executable):
    return {"RUNFILES_MANIFEST_FILE": f"{executable}.runfiles_manifest", "RUNFILES_DIR": f"{executable}.runfiles"}


def run_launch(project, prepared, metadata, native, launch, *, offline):
    if project.backend == "xmake":
        executable, environment = xmake_launch_info(project, metadata, native)
    else:
        executable, environment = bazel_launch_info(project, prepared, metadata, native, offline=offline)
    return run_logged([executable, *launch.arguments], metadata / f"launch-{launch.name}.log",
                      cwd=launch.directory, env=environment, check=False)
