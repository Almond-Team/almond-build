"""Use the existing Windows tool discovery and provisioning for the CLI."""

import json
import os
import sys
import sysconfig
from pathlib import Path

from almond_build.integrations.configuration import discover_profile_environment
from almond_build.project.project_config import Project, workspace_root
from almond_build.integrations.tools import (
    DEFAULT_MANIFEST, bazel_command, project_tools, read_manifest, tool_overrides,
)
from almond_build.integrations.windows import add_windows_arguments


def register(commands):
    env = commands.add_parser("env", help="Inspect and prepare the toolchain",
        description="Inspect and prepare the toolchain",
    )
    actions = env.add_subparsers(dest="action", required=True)
    for action, description in {
        "doctor": "Inspect the Windows toolchain and required tools",
        "tools": "List compatible build utilities without downloading",
        "setup": "Prepare the pinned toolchain for the selected backend",
    }.items():
        parser = actions.add_parser(action, help=description, description=description)
        parser.add_argument("--backend", choices=("xmake", "bazel"),
            help="Backend whose required tools to inspect or prepare",
        )
        parser.add_argument("--profile", help="Declared project profile used to select toolchain settings")
        parser.add_argument("--manifest", type=Path, help="Path to the pinned Windows tool manifest")
        parser.add_argument("--cache-dir", type=Path, help="Directory holding cached tool downloads")
        parser.add_argument("--tool", action="append", default=[], metavar="NAME=PATH",
            help="Override an installed executable for this tool. Repeat as needed",
        )
        parser.add_argument("--offline", action="store_true", help="Use installed or cached tools only")
        parser.add_argument("--json", action="store_true", help="Output a machine-readable report")
        add_windows_arguments(parser)
        parser.set_defaults(handler=environment_command)


def environment_command(args):
    manifest_path = args.manifest or DEFAULT_MANIFEST
    manifest = read_manifest(manifest_path)
    root = workspace_root(args.workspace, required=False)
    project = Project.load(root) if root is not None else None
    if project and project.manifest:
        project = project.for_backend(args.backend)
    workspace = root or args.workspace or Path.cwd()
    cache = (args.cache_dir or workspace / "build/tools").resolve()
    backend = args.backend or (project.backend if project else "xmake")
    names = ("conan", "xmake") if backend == "xmake" else ("conan", "bazel", "bazelisk")
    entries = {name: manifest["tools"][name] for name in names}
    overrides = tool_overrides(args.tool, entries)
    local_conan = Path(sysconfig.get_path("scripts")) / ("conan.exe" if os.name == "nt" else "conan")
    if "conan" not in overrides and local_conan.is_file():
        overrides["conan"] = local_conan

    window_options = project.tools.windows_options(args) if project else args
    report = {} if args.action == "tools" else discover_profile_environment(window_options, manifest)
    if project is not None:
        report["profile"], _ = project.profile(args.profile)
    tools = project_tools(project, entries, cache, overrides, prepare=args.action == "setup", offline=args.offline)
    report.update(backend=backend, cache=str(cache), tools=tools)
    if "bazel" in entries:
        report["bazel_command"] = bazel_command(tools, cache, entries["bazel"])
    missing = [name for name, tool in tools.items() if not tool["path"]]
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for key in ("msvc", "clang_cl", "sdk"):
            if key in report:
                print(f"{key} {report[key]['version']}")
        for tool, details in tools.items():
            path = details["path"] or "unavailable"
            print(f"{tool} {details['expected_version']}  {path}")
            for diagnostic in details["diagnostics"]:
                print(f"  {diagnostic}", file=sys.stderr)
    return int(bool(missing))
