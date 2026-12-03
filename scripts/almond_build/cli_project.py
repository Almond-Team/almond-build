"""Inspect and manage the project selected by the user."""

import json
from dataclasses import asdict
from pathlib import Path

from .project_builder import ensure_bzlmod_lock
from .project_config import (
    BACKENDS, COMPILERS, CONFIG_NAME, KINDS, PROFILE_MODES, RUNTIMES, STANDARDS, Profile, Project,
    add_profile, create_config, enable_managed_requirements, set_default_profile,
)
from .project_dependencies import create_lock, export_integration
from .project_features import FEATURES, add_ignores, enable, status
from .project_templates import choose, scaffold
from .windows import SetupError, add_windows_arguments


def register(commands):
    project = commands.add_parser("project", help="Create and configure C++ projects")
    actions = project.add_subparsers(dest="action", required=True)
    init = actions.add_parser("init", help="Create a locked C++ project")
    init.add_argument("path", nargs="?", type=Path)
    init.add_argument("--backend", choices=BACKENDS)
    init.add_argument("--cppstd", choices=STANDARDS, type=int)
    init.add_argument("--kind", choices=KINDS)
    init.add_argument("--with", dest="features", choices=FEATURES, action="append", default=[])
    init.add_argument("--offline", action="store_true")
    init.set_defaults(handler=init_command)
    adopt = actions.add_parser("adopt", help="Connect existing Conan and build files")
    adopt.add_argument("path", nargs="?", type=Path)
    adopt.add_argument("--backend", choices=BACKENDS)
    adopt.add_argument("--cppstd", choices=STANDARDS, type=int)
    adopt.add_argument("--kind", choices=KINDS)
    adopt.add_argument("--with", dest="features", choices=FEATURES, action="append", default=[])
    adopt.add_argument("--manage-requirements", action="store_true",
                       help="Manage a declarations file already consumed by the recipe")
    adopt.add_argument("--offline", action="store_true")
    adopt.set_defaults(handler=adopt_command)
    ignore = actions.add_parser("add-ignore", help="Add missing generated-file ignore rules")
    ignore.add_argument("--check", action="store_true")
    ignore.set_defaults(handler=ignore_command)
    feature = actions.add_parser("feature", help="Manage optional project integrations")
    features = feature.add_subparsers(dest="operation", required=True)
    features.add_parser("status", help="Show enabled optional integrations")
    feature_enable = features.add_parser("enable", help="Enable an optional integration")
    feature_enable.add_argument("name", choices=FEATURES)
    feature.set_defaults(handler=feature_command)
    info = actions.add_parser("info", help="Show the selected project and its lockfiles")
    info.set_defaults(handler=info_command)
    profile = actions.add_parser("profile", help="Manage named Conan configurations")
    profiles = profile.add_subparsers(dest="operation", required=True)
    profiles.add_parser("list", help="List declared profiles")
    show = profiles.add_parser("show", help="Show configuration and optionally generate profiles")
    show.add_argument("name", nargs="?")
    show.add_argument("--prepare", action="store_true")
    add_windows_arguments(show)
    add = profiles.add_parser("add", help="Declare a named profile")
    add.add_argument("name")
    add.add_argument("--compiler", choices=COMPILERS, default="msvc")
    add.add_argument("--cppstd", type=int, choices=STANDARDS)
    add.add_argument("--mode", choices=PROFILE_MODES, default="debug")
    add.add_argument("--runtime", choices=RUNTIMES)
    default = profiles.add_parser("default", help="Select the default profile")
    default.add_argument("name")
    profile.set_defaults(handler=profile_command)
    return actions


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def init_command(args):
    base = args.workspace or Path.cwd()
    root = (base / (args.path or Path("."))).resolve()
    if (root / CONFIG_NAME).is_file():
        project = Project.load(root)
        for name in ("backend", "cppstd", "kind"):
            chosen = getattr(args, name)
            if chosen is not None and chosen != getattr(project, name):
                raise SetupError(f"{root} already declares {name}={getattr(project, name)}.")
    else:
        if any((root / file).exists() for file in ("conanfile.py", "conanfile.txt", "xmake.lua", "MODULE.bazel")):
            raise SetupError(f"{root} already contains a build project. Run almond project adopt.")
        name = root.name.lower()
        if not name or not name[0].isalnum() or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-._" for char in name):
            raise SetupError("Choose a project directory with a name made of letters, digits, dots, underscores or hyphens.")
        project = create_config(
            root, name, choose(args.backend, "Build backend", BACKENDS),
            choose(args.cppstd, "C++ standard", STANDARDS), choose(args.kind, "Project type", KINDS),
        )
    reference = export_integration(project)
    scaffold(project, reference)
    finish_initialization(enable_managed_requirements(project), args)


def adopt_command(args):
    root = ((args.workspace or Path.cwd()) / (args.path or Path("."))).resolve()
    if not any((root / file).is_file() for file in ("conanfile.py", "conanfile.txt")):
        raise SetupError(f"No conanfile.py or conanfile.txt in {root}.")
    detected = [backend for backend, file in (("xmake", "xmake.lua"), ("bazel", "MODULE.bazel"))
                if (root / file).is_file()]
    if args.backend and args.backend not in detected:
        raise SetupError(f"No {args.backend} project definition in {root}.")
    if not detected:
        raise SetupError(f"No xmake.lua or MODULE.bazel in {root}.")
    if (root / CONFIG_NAME).is_file():
        project = Project.load(root)
        for key in ("backend", "cppstd", "kind"):
            chosen = getattr(args, key)
            if chosen is not None and chosen != getattr(project, key):
                raise SetupError(f"{root} already declares {key}={getattr(project, key)}.")
    else:
        project = create_config(root, root.name, choose(args.backend, "Build backend", detected),
                                choose(args.cppstd, "C++ standard", STANDARDS),
                                choose(args.kind, "Project type", KINDS))
    if args.manage_requirements:
        project = enable_managed_requirements(project)
    finish_initialization(project, args)


def finish_initialization(project, args):
    for feature in args.features:
        enable(project, feature)
    add_ignores(project)
    lock = create_lock(project, offline=args.offline)
    ensure_bzlmod_lock(project, offline=args.offline)
    emit({"workspace": project.root, "backend": project.backend, "cppstd": project.cppstd, "conan_lock": lock})


def ignore_command(args):
    emit(add_ignores(Project.load(args.workspace), check=args.check))


def feature_command(args):
    project = Project.load(args.workspace)
    if args.operation == "enable":
        enable(project, args.name)
    emit(status(project.root))


def info_command(args):
    project = Project.load(args.workspace)
    report = asdict(project)
    report["lockfiles"] = {"conan": project.root / "conan.lock"}
    if project.backend == "bazel":
        report["lockfiles"]["bzlmod"] = project.root / "MODULE.bazel.lock"
    emit(report)


def profile_command(args):
    project = Project.load(args.workspace)
    if args.operation == "list":
        emit({"default": project.default_profile, "profiles": asdict(project)["profiles"]})
    elif args.operation == "show":
        name, profile = project.profile(args.name)
        report = {"name": name, **asdict(profile)}
        if args.prepare:
            report.update(project.prepare(name, args))
        emit(report)
    elif args.operation == "add":
        profile = Profile(args.compiler, args.cppstd or project.cppstd, args.mode, args.runtime)
        add_profile(project, args.name, profile)
    elif args.operation == "default":
        set_default_profile(project, args.name)
