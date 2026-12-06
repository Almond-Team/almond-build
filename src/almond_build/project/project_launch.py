"""Resolve launch settings for both the command line and generated solutions."""

import json
import os
from dataclasses import dataclass
from pathlib import Path

from almond_build.integrations.bazel_ide import input_path, runfiles_directories
from almond_build.integrations.conan_graph import run_logged
from .managed_model import resolve_model
from .project_builder import bazel_run, install_dependencies, native_target, xmake_run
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
    environment: dict[str, str]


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
    return Launch(name, target, directory, tuple(launch["args"]), launch.get("env", {}))


def xmake_launch_info(project, metadata, native, overrides, dll_dirs):
    result = xmake_run(project, metadata, "lua", ("-c", XMAKE_LAUNCH_INFO, native), log=False)
    info = json.loads(result.stdout.strip().splitlines()[-1])
    toolchain, environment = xmake_environment(metadata)
    native_paths = ()
    for name, values in info["add"].items():
        name = name.upper()
        if name == "PATH":
            native_paths = values
            prepend_runtime_paths(environment, native_paths)
        else:
            environment[name] = os.pathsep.join(value for value in (*values, environment.get(name)) if value)
    for name, values in info["set"].items():
        name = name.upper()
        if name == "PATH":
            native_paths = values
        environment[name] = os.pathsep.join(values)
    extra_paths = ()
    if "PATH" in overrides:
        # Xmake's Windows runenv includes toolchain directories and inherits the host PATH.
        # Keep its additional target directories ahead of the requested search path.
        existing = {os.path.normcase(os.path.normpath(path)) for value in (
            os.environ.get("PATH", ""), overrides["PATH"],
        ) for path in value.split(os.pathsep) if path}
        extra_paths = [path for path in native_paths if os.path.normcase(os.path.normpath(path)) not in existing]
    environment.update(overrides)
    runtime = toolchain.get("runtime_dirs", ())
    prepend_runtime_paths(environment, (*runtime, *dll_dirs, *extra_paths))
    return Path(info["file"]), environment


def bazel_launch_info(project, prepared, metadata, native, overrides, dll_dirs, *, offline):
    result = bazel_run(project, prepared, metadata, "cquery",
                       (native, "--output=starlark", f"--starlark:expr={BAZEL_LAUNCH_INFO}"), offline=offline)
    info = json.loads(result.stdout)
    result = bazel_run(project, prepared, metadata, "info", offline=offline)
    locations = dict(line.split(": ", 1) for line in result.stdout.splitlines() if ": " in line)
    execution_root, output_base = Path(locations["execution_root"]), Path(locations["output_base"])
    executable = input_path(info["file"], project.root, execution_root)
    runtime = prepared["configuration"].get("diagnostic", {}).get("runtime_dirs", ())
    environment = {**os.environ, **overrides, **bazel_runfiles_environment(executable)}
    runfiles = runfiles_directories(info["dlls"], project.root, execution_root, output_base)
    prepend_runtime_paths(environment, (*runtime, *runfiles, *dll_dirs))
    return executable, environment


def prepend_runtime_paths(environment, directories):
    if directories:
        paths = [*map(str, directories), *environment.get("PATH", "").split(os.pathsep)]
        environment["PATH"] = os.pathsep.join(dict.fromkeys(path for path in paths if path))


def bazel_runfiles_environment(executable):
    return {"RUNFILES_MANIFEST_FILE": f"{executable}.runfiles_manifest", "RUNFILES_DIR": f"{executable}.runfiles"}


def prepare_launch(project, prepared, launch, *, offline, build_missing, dll_dirs=()):
    metadata = install_dependencies(project, prepared, offline=offline, build_missing=build_missing)
    native = native_target(project, prepared, launch.target)
    directories = [(project.root / path).resolve() for path in dll_dirs]
    if project.backend == "xmake":
        xmake_run(project, metadata, "f")
        xmake_run(project, metadata, "build", ("-y", native))
        executable, environment = xmake_launch_info(project, metadata, native, launch.environment, directories)
    else:
        bazel_run(project, prepared, metadata, "build", (native,), offline=offline)
        executable, environment = bazel_launch_info(project, prepared, metadata, native, launch.environment,
                                                    directories, offline=offline)
    return [executable, *launch.arguments], environment, metadata / f"launch-{launch.name}.log"


def run_launch(project, prepared, launch, *, offline, build_missing, dll_dirs=()):
    command, environment, log = prepare_launch(project, prepared, launch, offline=offline,
                                               build_missing=build_missing, dll_dirs=dll_dirs)
    return run_logged(command, log, cwd=launch.directory, env=environment, check=False)
