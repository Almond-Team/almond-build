"""Use the prepared tools and expose the existing qualification scenarios."""

import argparse
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from .cli_build import without_separator
from .cli_project import emit
from .conan_graph import CONAN_CLI, read_json, run_logged, write_json
from .project_builder import bazel_invocation, dependency_metadata
from .project_config import Project
from .project_dependencies import project_conan
from .resources import resource_root
from .tools import read_manifest, resolve_tool
from .windows import SetupError
from .xmake_config import xmake_environment


def register(commands):
    parser = commands.add_parser("tool", help="Run a native tool with the prepared environment")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    run = actions.add_parser("run")
    run.add_argument("--profile")
    run.add_argument("--offline", action="store_true")
    run.add_argument("name")
    run.add_argument("arguments", nargs=argparse.REMAINDER)
    parser.set_defaults(handler=tool_command)

    parser = commands.add_parser("qualify", help="Run an Almond Build qualification scenario")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    show = actions.add_parser("show")
    show.add_argument("scenario")
    run = actions.add_parser("run")
    run.add_argument("scenario")
    run.add_argument("arguments", nargs=argparse.REMAINDER)
    actions.add_parser("report")
    parser.set_defaults(handler=qualify_command)


def native_call(arguments, workspace, environment=None):
    return subprocess.run(arguments, cwd=workspace, env=environment, check=False).returncode


def tool_command(args):
    manifest = read_manifest(resource_root() / "config/windows-tools.json")
    entries = manifest["tools"] | manifest["quality_tools"] | manifest["optional_tools"]
    if args.action == "list":
        emit({name: row["version"] for name, row in entries.items()})
        return 0
    project = Project.load(args.workspace)
    arguments = without_separator(args.arguments)
    env = None
    if args.name == "conan":
        conan = project_conan(project)
        command = [sys.executable, "-B", "-c", CONAN_CLI]
        env = conan.env
    elif args.name == "bazel":
        prepared = project.prepare(args.profile)
        command, flags, env = bazel_invocation(project, prepared, offline=args.offline)
        if project.backend == "bazel" and arguments[:1] and arguments[0] in {
            "build", "run", "test", "cquery", "aquery",
        }:
            metadata = dependency_metadata(project, prepared)
            env["ALMOND_BAZEL_PACKAGES"] = str(metadata / "almond-bazel-packages.json")
            arguments = [arguments[0], "--lockfile_mode=error", *flags, *arguments[1:]]
    else:
        command = [find_tool(project, args.name, entries)]
        if args.name == "xmake" and project.backend == "xmake" and arguments not in (["--version"], ["--help"]):
            prepared = project.prepare(args.profile)
            _, env = xmake_environment(dependency_metadata(project, prepared))
            arguments = [*arguments[:1], "-P", project.root, *arguments[1:]]
    return native_call([*command, *arguments], project.root, env)


def find_tool(project, name, entries=None):
    if entries and name in entries:
        result = resolve_tool(name, entries[name], project.root / "build/tools")
        if result["path"]:
            return result["path"]
        raise SetupError("\n".join(result["diagnostics"]))
    executable = shutil.which(name)
    if executable:
        return executable
    raise SetupError(f"Tool {name!r} is unavailable. Select or prepare it for this workspace.")


def qualify_command(args):
    start = (args.workspace or Path.cwd()).resolve()
    root = next((path for path in (start, *start.parents, resource_root())
                 if (path / "tests/verify_windows.py").is_file()), None)
    if root is None:
        raise SetupError("Qualification requires an Almond Build checkout. Select it with --workspace.")
    scenarios = {path.stem.removeprefix("verify_").replace("_", "-"): path
                 for path in (root / "tests").glob("verify_*.py")}
    if args.action == "list":
        emit({key: str(value.relative_to(root)) for key, value in sorted(scenarios.items())})
        return 0
    results = root / "build/qualify"
    if args.action == "report":
        emit([read_json(path) for path in sorted(results.glob("*/result.json"))])
        return 0
    entry = scenarios.get(args.scenario)
    if not entry:
        raise SetupError(f"Unknown qualification scenario {args.scenario!r}. Run almond qualify list.")
    if args.action == "show":
        return native_call([sys.executable, "-B", entry, "--help"], root)
    destination = results / uuid.uuid4().hex
    native = without_separator(args.arguments)
    help_text = run_logged([sys.executable, "-B", entry, "--help"], log=None, cwd=root).stdout
    output = None
    for option in ("--work", "--output"):
        if not re.search(rf"(?m)^\s+{option}\s+\w+", help_text):
            continue
        for index, value in enumerate(native):
            if value == option and index + 1 < len(native):
                output = (root / native[index + 1]).resolve()
                break
            if value.startswith(option + "="):
                output = (root / value.split("=", 1)[1]).resolve()
                break
        if output is None:
            output = destination / option[2:]
            native = [*native, option, output]
        break
    log = destination / "scenario.log"
    result = run_logged([sys.executable, "-B", entry, *native], log, cwd=root, check=False, timeout=3600)
    status = "failed" if result.returncode else "passed"
    if args.scenario == "hip-sdk" and not result.returncode:
        probe = read_json(output / "hip-sdk.json")["device_query"]
        status = probe["status"]
    report = {"scenario": args.scenario, "status": status, "exit_code": result.returncode, "log": str(log),
              "output": str(output) if output else None}
    write_json(destination / "result.json", report)
    emit(report)
    return result.returncode
