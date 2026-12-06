"""Inspect or prepare the project's single, explicitly locked Conan graph."""

import subprocess
import sys
from pathlib import Path

from . import cli_bzlmod, cli_catalog, cli_dependency_edits, cli_editable, cli_vendor
from .output import emit
from almond_build.integrations.conan_graph import CONAN_CLI, dependency_edges, graph_error, package_records, profiles, python_requires
from almond_build.project.project_builder import install_dependencies
from almond_build.project.project_config import Project
from almond_build.project.project_dependencies import (
    create_lock, export_integration, option_arguments, profile_rows, project_conan, remote_arguments, sync_vendor,
    selected_remote, verify_lock,
)
from almond_build.integrations.windows import SetupError


def register(commands):
    dependencies = commands.add_parser("deps", help="Inspect and manage project dependencies",
        description="Inspect and manage project dependencies",
    )
    actions = dependencies.add_subparsers(dest="action", required=True)
    for action, description in {
        "list": "List declared direct requirements",
        "graph": "Show the resolved host and build dependency graph",
        "check": "Check the graph and binary availability",
        "sync": "Prepare the locked dependencies and builder metadata",
    }.items():
        parser = actions.add_parser(action, help=description, description=description)
        resolution_arguments(parser)
        parser.add_argument("--backend", choices=("xmake", "bazel"),
            help="Backend to use. Defaults to [project].backend",
        )
        if action == "sync":
            parser.add_argument("--build-missing", action="store_true",
                help="Allow Conan to build missing dependency binaries",
            )
        parser.set_defaults(handler=dependencies_command)
    lock = actions.add_parser("lock", help="Manage the checked-in Conan lock",
        description="Manage the checked-in Conan lock",
    )
    lock_actions = lock.add_subparsers(dest="operation", required=True)
    for verb in ("create", "check"):
        summary = {
            "create": "Resolve dependencies and write the Conan lockfile",
            "check": "Validate the project against the existing Conan lockfile",
        }[verb]
        parser = lock_actions.add_parser(verb, help=summary, description=summary)
        resolution_arguments(parser)
    lock.set_defaults(handler=lock_command)
    remote = actions.add_parser("remote", help="Manage remotes in the project Conan cache",
        description="Manage remotes in the project Conan cache",
    )
    remotes = remote.add_subparsers(dest="operation", required=True)
    remotes.add_parser("list",
        help="List remotes in the project Conan cache",
        description="List remotes in the project Conan cache",
    )
    add = remotes.add_parser("add",
        help="Register a remote in the project Conan cache",
        description="Register a remote in the project Conan cache",
    )
    add.add_argument("name", help="Name for the Conan remote")
    add.add_argument("url", help="URL of the Conan remote")
    login = remotes.add_parser("login",
        help="Authenticate to a registered Conan remote",
        description="Authenticate to a registered Conan remote",
    )
    login.add_argument("name", help="Name of the registered remote")
    remote.set_defaults(handler=remote_command)
    cli_dependency_edits.register(actions, lock_actions, resolution_arguments)
    cli_vendor.register(actions, resolution_arguments)
    cli_catalog.register(actions)
    cli_bzlmod.register(actions)
    cli_editable.register(actions, resolution_arguments)
    return actions


def resolution_arguments(parser):
    parser.add_argument("--profile", help="Select a declared project profile")
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--offline", action="store_true",
        help="Use local tools and cached dependencies. Ignore conan.default_remote",
    )
    sources.add_argument("--remote",
        help="Use this remote in the project Conan home. Overrides conan.default_remote",
    )


def dependencies_command(args):
    project = Project.load(args.workspace, args.backend)
    remote = selected_remote(project, args.offline, args.remote)
    prepared = project.prepare(args.profile)
    if args.action == "sync":
        metadata = install_dependencies(project, prepared, offline=args.offline,
                                        build_missing=args.build_missing, remote=remote)
        emit({"metadata": metadata, **prepared})
        return 0
    lock = project.root / "conan.lock"
    if not lock.is_file():
        raise SetupError(f"Missing {lock}. Run almond deps lock create.")
    directory = Path(prepared["profiles"]["directory"])
    conan = project_conan(project)
    export_integration(project)
    sync_vendor(project)
    graph = conan.graph(project.root, [*profiles(directory), *option_arguments(project.root),
                                      *remote_arguments(args.offline, remote), "--lockfile", lock],
                        directory / "dependency-graph.json")
    if error := graph_error(graph):
        raise SetupError(f"Conan graph could not be resolved: {error}. Report: {directory / 'dependency-graph.json'}")
    packages = package_records(graph)
    edges = dependency_edges(graph)
    root = next(node for node in graph["graph"]["nodes"].values() if node["recipe"] == "Consumer")
    consumer = root.get("ref") or "consumer"
    direct = [edge for edge in edges if edge["from"] == consumer and edge.get("direct")]
    if args.action == "list":
        emit({"requirements": direct})
    elif args.action == "check":
        missing = [row for row in packages if row["binary"] in {"Missing", "Invalid"}]
        emit({"available": not missing, "missing": missing, "packages": packages})
        return int(bool(missing))
    else:
        emit({"packages": packages, "edges": edges, "python_requires": python_requires(graph)})
    return 0


def lock_command(args):
    project = Project.load(args.workspace)
    remote = selected_remote(project, args.offline, args.remote)
    if args.operation == "create":
        emit({"lock": create_lock(project, offline=args.offline, remote_name=remote)})
        return 0
    lock = project.root / "conan.lock"
    if not lock.is_file():
        raise SetupError(f"Missing {lock}. Run almond deps lock create.")
    rows = [(name, [*arguments, *option_arguments(project.root)]) for name, arguments in profile_rows(project)]
    if args.profile:
        project.profile(args.profile)
        rows = [row for row in rows if row[0] == args.profile]
    log_dir = project.root / "build/conan/logs/check"
    export_integration(project)
    sync_vendor(project)
    verify_lock(project_conan(project), project.root, lock, rows,
                remote_arguments(args.offline, remote), log_dir)
    emit({"lock": lock, "profiles": [name for name, _ in rows]})
    return 0


def remote_command(args):
    project = Project.load(args.workspace)
    conan = project_conan(project)
    if args.operation == "login":
        return subprocess.run([sys.executable, "-B", "-c", CONAN_CLI, "remote", "login", args.name],
                              cwd=project.root, env=conan.env, check=False).returncode
    if args.operation == "add":
        result = conan.run("remote", "add", args.name, args.url)
    else:
        result = conan.run("remote", "list", "--format=json")
    print(result.stdout.strip())
    return 0
