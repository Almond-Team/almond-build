"""Prepare and invoke whole-project build operations."""

import argparse
import shutil
from pathlib import Path

from .arguments import without_separator
from almond_build.project.project_builder import bazel_run, dependency_metadata, install_dependencies, native_target, xmake_run
from almond_build.project.project_config import BACKENDS, Project
from almond_build.project.project_launch import resolve_launch, run_launch
from almond_build.integrations.windows import SetupError


def register(commands):
    group = commands.add_parser("build", help="Configure, build and run the selected project",
        description="Configure, build and run the selected project",
    )
    group.add_argument("--profile", help="Declared profile to use. Defaults to [project].default_profile")
    group.add_argument("--backend", choices=BACKENDS, help="Backend to use. Defaults to [project].backend")
    group.add_argument("--offline", action="store_true", help="Use available local tools and cached dependencies")
    group.add_argument("--target", help="Project target identifier or a native backend target")
    group.add_argument("--build-missing", action="store_true",
        help="Allow Conan to build missing dependency binaries",
    )
    group.set_defaults(handler=build_command, action="project", target=None, profile=None, offline=False,
                       build_missing=False, arguments=[], prefix=None, launch=None)
    actions = group.add_subparsers(dest="action")
    for action in ("project", "configure", "targets", "run", "install", "clean"):
        summary = {
            "project": "Prepare the active configuration and build the project",
            "configure": "Prepare the locked toolchain and dependencies without compiling",
            "targets": "List targets exposed by the selected backend",
            "run": "Build and run an executable target",
            "install": "Install a prepared target to a prefix",
            "clean": "Remove build products of the selected configuration",
        }[action]
        parser = actions.add_parser(action, help=summary, description=summary)
        parser.add_argument("--profile", default=argparse.SUPPRESS,
            help="Declared profile to use. Defaults to [project].default_profile",
        )
        parser.add_argument("--backend", choices=BACKENDS, default=argparse.SUPPRESS,
            help="Backend to use. Defaults to [project].backend",
        )
        parser.add_argument("--offline", action="store_true", default=argparse.SUPPRESS,
            help="Use available local tools and cached dependencies",
        )
        if action in {"project", "run", "configure"}:
            parser.add_argument("--build-missing", action="store_true", default=argparse.SUPPRESS,
                help="Allow Conan to build missing dependency binaries",
            )
        if action in {"project", "run", "install", "clean"}:
            parser.add_argument("--target", default=argparse.SUPPRESS,
                help="Project target identifier or a native backend target",
            )
        if action == "run":
            parser.add_argument("--launch", help="Named launch with arguments, working directory and environment")
            parser.add_argument("--dll-dir", type=Path, action="append", default=[],
                help="Prepend a DLL directory to PATH for a named launch. May be repeated",
            )
            parser.add_argument("arguments", nargs=argparse.REMAINDER,
                help="Arguments to pass to the executable after --",
            )
        elif action == "install":
            parser.add_argument("--prefix", help="Installation prefix passed to the native builder")


def build_command(args):
    args.action = args.action or "project"
    project = Project.load(args.workspace, args.backend)
    name, _ = project.profile(args.profile)
    launch = resolve_launch(project, name, args.launch, manual=bool(args.target or without_separator(args.arguments)))
    if getattr(args, "dll_dir", ()) and not launch:
        raise SetupError("build run --dll-dir requires --launch.")
    return execute_build(project, project.prepare(name), args, launch)


def execute_build(project, prepared, args, launch=None):
    if launch:
        result = run_launch(project, prepared, launch, offline=args.offline, build_missing=args.build_missing,
                            dll_dirs=args.dll_dir)
        return print_build_result(result, diagnostics=True)
    if args.target or (project.manifest and args.action == "run"):
        args.target = native_target(project, prepared, args.target)
    if args.action in {"project", "configure", "run", "install", "targets"}:
        metadata = install_dependencies(project, prepared, offline=args.offline, build_missing=args.build_missing)
    else:
        metadata = dependency_metadata(project, prepared)
    if project.backend == "xmake":
        result = build_xmake(project, prepared, metadata, args)
    else:
        result = build_bazel(project, prepared, metadata, args)
    return print_build_result(result)


def print_build_result(result, *, diagnostics=False):
    if result.stdout:
        print(result.stdout.strip())
    if result.stderr and (diagnostics or not result.stdout):
        print(result.stderr.strip())
    return result.returncode


def build_xmake(project, prepared, metadata, args):
    selected = (args.target,) if args.target else ()
    if args.action == "targets":
        xmake_run(project, metadata, "f")
        return xmake_run(project, metadata, "show", ("-l", "targets"))
    if args.action in {"project", "configure", "run", "install"}:
        configured = xmake_run(project, metadata, "f")
        if args.action == "configure":
            return configured
    if args.action in {"project", "run", "install"}:
        built = xmake_run(project, metadata, "build", ("-y", *selected))
        if args.action == "project":
            return built
    if args.action == "run":
        program = without_separator(args.arguments)
        target = selected or ((project.name,) if program else ())
        return xmake_run(project, metadata, "run", (*target, *program))
    if args.action == "install":
        prefix = install_prefix(project, prepared, args.prefix)
        return xmake_run(project, metadata, "install", ("-o", prefix, *selected))
    return xmake_run(project, metadata, "clean", selected)


def build_bazel(project, prepared, metadata, args):
    target = args.target or native_target(project, prepared) or f"//:{project.name}"
    if args.action == "clean" and args.target:
        raise SetupError("Bazel clean applies to the selected configuration.")
    if args.action == "install":
        return install_bazel(project, prepared, metadata, args, target)
    operation, arguments = {
        "project": ("build", (args.target or "//...",)),
        "configure": ("build", ("--nobuild", args.target or "//...")),
        "targets": ("query", ("//...",)),
        "run": ("run", (target, "--", *without_separator(args.arguments))),
        "clean": ("clean", ()),
    }[args.action]
    return bazel_run(project, prepared, metadata, operation, arguments, offline=args.offline)


def install_prefix(project, prepared, prefix):
    return Path(prefix).resolve() if prefix else project.root / "build/install" / prepared["configuration"]["key"]


def install_bazel(project, prepared, metadata, args, target):
    result = bazel_run(project, prepared, metadata, "build", (target,), offline=args.offline)
    files = bazel_run(project, prepared, metadata, "cquery", ("--output=files", target),
                      offline=args.offline).stdout.splitlines()
    root = Path(bazel_run(project, prepared, metadata, "info", ("execution_root",),
                          offline=args.offline).stdout.strip())
    prefix = install_prefix(project, prepared, args.prefix)
    installed = 0
    for filename in files:
        source = root / filename.strip()
        if not source.is_file():
            continue
        folder = "bin" if source.suffix.lower() in {".exe", ".dll", ".pdb"} else "lib"
        destination = prefix / folder / source.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        installed += 1
    if not installed:
        raise SetupError(f"Bazel target {target} did not expose a file to install.")
    print(f"Installed {installed} output(s) to {prefix}.")
    return result
