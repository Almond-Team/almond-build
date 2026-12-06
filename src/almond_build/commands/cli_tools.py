"""Use the prepared tools and expose the existing qualification scenarios."""

import argparse
import re
import sys
import uuid
from pathlib import Path

from .arguments import without_separator
from .output import emit
from almond_build.integrations.conan_graph import CONAN_CLI, read_json, run_logged, write_json
from almond_build.project.managed_guard import SELECTION
from almond_build.project.project_builder import bazel_invocation, dependency_metadata
from almond_build.project.project_config import Project
from almond_build.project.project_dependencies import project_conan
from almond_build.project.tool_settings import bazel_flags
from almond_build.resources import resource_root
from almond_build.integrations.tools import DEFAULT_MANIFEST, find_tool, native_call, read_manifest
from almond_build.integrations.windows import SetupError
from almond_build.integrations.xmake_config import xmake_environment


BAZEL_STARTUP_VALUES = {
    "--bazelrc", "--connect_timeout_secs", "--digest_function", "--experimental_cgroup_parent",
    "--extra_classpath", "--failure_detail_out", "--host_jvm_args", "--install_base", "--io_nice_level",
    "--local_startup_timeout_secs", "--macos_qos_class", "--max_idle_secs", "--output_base",
    "--output_user_root", "--server_javabase", "--server_jvm_out",
}
BAZEL_PREPARED_ACTIONS = {"build", "run", "test", "cquery", "aquery", "query", "info"}


def bazel_action(arguments):
    remaining = iter(enumerate(arguments))
    for index, value in remaining:
        if value in BAZEL_STARTUP_VALUES:
            next(remaining, None)
        elif not value.startswith("-"):
            return index, value
    return None, None


def register(commands):
    parser = commands.add_parser("tool", help="Run a native tool with the prepared environment",
        description="Run a native tool with the prepared environment",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list",
        help="List tool names and versions in the pinned manifest",
        description="List tool names and versions in the pinned manifest",
    )
    run = actions.add_parser("run",
        help="Run a native tool with its prepared build environment",
        description=("Run a native tool with its prepared build environment. For Bazel build and query commands, "
                     "first prepare the Bazel profile with almond deps sync --backend bazel."),
    )
    run.add_argument("--profile", help="Declared profile to use. Defaults to [project].default_profile")
    run.add_argument("--offline", action="store_true", help="Use available local tools and cached dependencies")
    run.add_argument("name", help="Name of a tool from the pinned manifest")
    run.add_argument("arguments", nargs=argparse.REMAINDER, help="Arguments to pass to the native tool after --")
    parser.set_defaults(handler=tool_command)

    parser = commands.add_parser("qualify", help="Run an Almond Build qualification scenario",
        description="Run an Almond Build qualification scenario",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list",
        help="List the packaged qualification scenarios",
        description="List the packaged qualification scenarios",
    )
    show = actions.add_parser("show",
        help="Show a qualification scenario and its required inputs",
        description="Show a qualification scenario and its required inputs",
    )
    show.add_argument("scenario", help="Qualification scenario ID from qualify list")
    run = actions.add_parser("run",
        help="Execute a qualification scenario",
        description="Execute a qualification scenario",
    )
    run.add_argument("scenario", help="Qualification scenario ID from qualify list")
    run.add_argument("arguments", nargs=argparse.REMAINDER,
        help="Arguments forwarded to the selected scenario after --",
    )
    actions.add_parser("report",
        help="Show where the qualification results are recorded",
        description="Show where the qualification results are recorded",
    )
    parser.set_defaults(handler=qualify_command)


def tool_command(args):
    manifest = read_manifest(DEFAULT_MANIFEST)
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
        position, action = bazel_action(arguments)
        if action in BAZEL_PREPARED_ACTIONS and project.manifest:
            project = project.for_backend("bazel")
        prepared = project.prepare(args.profile)
        command, flags, env = bazel_invocation(project, prepared, offline=args.offline)
        if project.backend == "bazel" and action in BAZEL_PREPARED_ACTIONS:
            metadata = dependency_metadata(project, prepared)
            if project.manifest:
                env["ALMOND_MANAGED_SELECTION"] = str(metadata / SELECTION)
                env.pop("ALMOND_BAZEL_PACKAGES", None)
            else:
                env["ALMOND_BAZEL_PACKAGES"] = str(metadata / "almond-bazel-packages.json")
                env.pop("ALMOND_MANAGED_SELECTION", None)
            if action == "query":
                flags = [flag for flag in flags if flag.startswith(("--repo_contents_cache=", "--repository_"))]
            arguments = [*arguments[:position + 1], "--lockfile_mode=error", *flags,
                         *bazel_flags(project.tools, action), *arguments[position + 1:]]
    else:
        command = [find_tool(project, args.name, entries)]
        if args.name == "xmake" and project.backend == "xmake" and arguments not in (["--version"], ["--help"]):
            prepared = project.prepare(args.profile)
            _, env = xmake_environment(dependency_metadata(project, prepared))
            arguments = [*arguments[:1], "-P", project.root, *arguments[1:]]
    return native_call([*command, *arguments], project.root, env)


def qualify_command(args):
    start = (args.workspace or Path.cwd()).resolve()
    checkout = next(
        ((path, path / relative) for path in (start, *start.parents, resource_root())
         for relative in ("tests/qualification", "tests")
         if (path / relative / "verify_windows.py").is_file()),
        None,
    )
    if checkout is None:
        raise SetupError("Qualification requires an Almond Build checkout. Select it with --workspace.")
    root, directory = checkout
    scenarios = {path.stem.removeprefix("verify_").replace("_", "-"): path
                 for path in directory.glob("verify_*.py")}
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
