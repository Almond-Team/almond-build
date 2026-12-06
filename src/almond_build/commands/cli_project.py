"""Inspect and manage the project selected by the user."""

import json
from dataclasses import asdict
from pathlib import Path

from .output import emit
from almond_build.project.managed_generate import generate
from almond_build.project.managed_migration import migrate, rollback
from almond_build.project.managed_model import BASE_MODES, MANIFEST_SCHEMA, default_profile_mode
from almond_build.project.project_builder import ensure_bzlmod_lock
from almond_build.project.project_config import (
    BACKENDS, COMPILERS, CONFIG_NAME, KINDS, PROFILE_MODES, RUNTIMES, STANDARDS, Profile, Project,
    add_profile, create_config, enable_managed_requirements, set_default_profile, workspace_root,
)
from almond_build.project.project_dependencies import create_lock, export_integration
from almond_build.project.project_features import FEATURES, add_ignores, enable, status
from almond_build.project.project_templates import choose, render, scaffold, write_new
from almond_build.integrations.windows import SetupError, add_windows_arguments


def register(commands):
    project = commands.add_parser("project", help="Create and configure C++ projects",
        description="Create and configure C++ projects",
    )
    actions = project.add_subparsers(dest="action", required=True)
    init = actions.add_parser("init", help="Create a locked C++ project", description="Create a locked C++ project")
    init.add_argument("path", nargs="?", type=Path, help="Project directory, or the current directory when omitted")
    init.add_argument("--backend", choices=BACKENDS, help="Primary backend to configure for the new project")
    init.add_argument("--also-backend", choices=BACKENDS, action="append", default=[],
        help="Enable another backend for a managed project. Repeat as needed",
    )
    init_mode = init.add_mutually_exclusive_group()
    init_mode.add_argument("--managed", dest="managed", action="store_true",
                           help="Generate build definitions from almond.toml (default for new projects)")
    init_mode.add_argument("--native", dest="managed", action="store_false",
                           help="Use the original templates for native build definitions")
    init.add_argument("--cppstd", choices=STANDARDS, type=int, help="C++ language standard for the new project")
    init.add_argument("--kind", choices=KINDS, help="Create an application or a library")
    init.add_argument("--with", dest="features", choices=FEATURES, action="append", default=[],
        help="Enable an optional integration. Repeat as needed",
    )
    init.add_argument("--offline", action="store_true", help="Use available local tools and cached dependencies")
    init.set_defaults(handler=init_command, managed=None)
    adopt = actions.add_parser("adopt", help="Connect existing Conan and build files",
        description="Connect existing Conan and build files",
    )
    adopt.add_argument("path", nargs="?", type=Path, help="Directory containing the existing project")
    adopt.add_argument("--backend", choices=BACKENDS, help="Backend of the native project being adopted")
    adopt.add_argument("--cppstd", choices=STANDARDS, type=int,
        help="Default C++ standard to record for the project",
    )
    adopt.add_argument("--kind", choices=KINDS, help="Record the project as an application or library")
    adopt.add_argument("--with", dest="features", choices=FEATURES, action="append", default=[],
        help="Enable an optional integration during adoption. Repeat as needed",
    )
    adopt.add_argument("--manage-requirements", action="store_true",
                       help="Manage a declarations file already consumed by the recipe")
    adopt.add_argument("--managed", action="store_true", help="Review migration to a generated project")
    adopt.add_argument("--manifest", type=Path, help="Proposed managed almond.toml")
    migration = adopt.add_mutually_exclusive_group()
    migration.add_argument("--apply", metavar="ID", help="Apply a reviewed managed migration")
    migration.add_argument("--rollback", metavar="ID", help="Restore the previous project files")
    adopt.add_argument("--offline", action="store_true", help="Use available local tools and cached dependencies")
    adopt.set_defaults(handler=adopt_command)
    generated = actions.add_parser("generate", help="Generate build files from a managed almond.toml",
        description="Generate build files from a managed almond.toml",
    )
    mode = generated.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Report discrepancies without writing files")
    mode.add_argument("--restore-generated", action="store_true", help="Replace edited files owned by the generator")
    generated.set_defaults(handler=generate_command)
    ignore = actions.add_parser("add-ignore", help="Add missing generated-file ignore rules",
        description="Add missing generated-file ignore rules",
    )
    ignore.add_argument("--check", action="store_true", help="Report missing ignore rules without editing the file")
    ignore.set_defaults(handler=ignore_command)
    feature = actions.add_parser("feature", help="Manage optional project integrations",
        description="Manage optional project integrations",
    )
    features = feature.add_subparsers(dest="operation", required=True)
    features.add_parser("status", help="Show enabled optional integrations",
        description="Show enabled optional integrations",
    )
    feature_enable = features.add_parser("enable", help="Enable an optional integration",
        description="Enable an optional integration",
    )
    feature_enable.add_argument("name", choices=FEATURES, help="Optional integration to enable")
    feature.set_defaults(handler=feature_command)
    info = actions.add_parser("info", help="Show the selected project and its lockfiles",
        description="Show the selected project and its lockfiles",
    )
    info.set_defaults(handler=info_command)
    profile = actions.add_parser("profile", help="Manage named Conan configurations",
        description="Manage named Conan configurations",
    )
    profiles = profile.add_subparsers(dest="operation", required=True)
    profiles.add_parser("list", help="List declared profiles", description="List declared profiles")
    show = profiles.add_parser("show", help="Show configuration and optionally generate profiles",
        description="Show configuration and optionally generate profiles",
    )
    show.add_argument("name", nargs="?", help="Declared profile name, or the project's default")
    show.add_argument("--prepare", action="store_true", help="Write the generated Conan host and build profiles")
    show.add_argument("--backend", choices=BACKENDS, help="Backend to use. Defaults to [project].backend")
    add_windows_arguments(show)
    add = profiles.add_parser("add", help="Declare a named profile", description="Declare a named profile")
    add.add_argument("name", help="Name of the new profile")
    add.add_argument("--compiler", choices=COMPILERS, default="msvc", help="Compiler driver, msvc by default")
    add.add_argument("--cppstd", type=int, choices=STANDARDS,
        help="Override the project's C++ standard for this profile",
    )
    add.add_argument("--mode", choices=PROFILE_MODES,
                     help="Build mode (inferred from a standard profile name in schema 2)")
    add.add_argument("--runtime", choices=RUNTIMES, help="Override the runtime linkage selected by the build mode")
    default = profiles.add_parser("default", help="Select the default profile",
        description="Select the default profile",
    )
    default.add_argument("name", help="Declared profile to make the project's default")
    profile.set_defaults(handler=profile_command)
    return actions


def generate_command(args):
    emit(generate(workspace_root(args.workspace), check=args.check, restore=args.restore_generated))


def managed_template(root, name, backend, backends, cppstd, kind):
    quote = json.dumps
    if not name or not name[0].isalpha() or not all(char.isascii() and (char.isalnum() or char in "_.-") for char in name):
        raise SetupError("Managed project names use lower-case letters, digits, dot, underscore or hyphen.")
    library = kind == "library"
    source = f"src/{name}.cpp" if library else "src/main.cpp"
    target_kind = "static" if library else "executable"
    lines = [
        f"schema = {MANIFEST_SCHEMA}", "", "[project]", f"backends = {quote(backends)}", f"backend = {quote(backend)}",
        f"cppstd = {cppstd}", 'default_profile = "debug"', "", "[package]", f"name = {quote(name)}",
        'version = "0.1.0"', f"backend = {quote(backend)}", f"main_target = {quote(name)}",
        "", f"[targets.{quote(name)}]", f"kind = {quote(target_kind)}", f"sources = [{quote(source)}]",
    ]
    if library:
        lines += [f"headers = [{quote(f'include/{name}.hpp')}]", 'public_includes = ["include"]']
    else:
        lines += ["", f"[targets.{quote(name + '-smoke')}]", 'kind = "test"', f"sources = [{quote(source)}]"]
    for mode in BASE_MODES:
        lines += ["", f"[profiles.{mode}]"]
    values = {"PROJECT_NAME": name, "IDENTIFIER": name.replace("-", "_").replace(".", "_")}
    write_new(root / source, render("library.cpp" if library else "main.cpp", values))
    if library:
        write_new(root / f"include/{name}.hpp", render("library.hpp", values))
    write_new(root / CONFIG_NAME, "\n".join(lines) + "\n")
    return Project.load(root)


def init_command(args):
    base = args.workspace or Path.cwd()
    root = (base / (args.path or Path("."))).resolve()
    if args.also_backend and args.managed is False:
        raise SetupError("--also-backend is only available for managed projects.")
    if (root / CONFIG_NAME).is_file():
        project = Project.load(root)
        if project.manifest and args.managed is False:
            raise SetupError("This project is managed. Omit --native to resume initialization.")
        if not project.manifest and (args.managed or args.also_backend):
            raise SetupError("This project uses a native manifest. Review a transition with project adopt --managed.")
        for name in ("backend", "cppstd", "kind"):
            chosen = getattr(args, name)
            if chosen is not None and chosen != getattr(project, name):
                raise SetupError(f"{root} already declares {name}={getattr(project, name)}.")
    else:
        native_files = ("conanfile.py", "conanfile.txt", "xmake.lua", "MODULE.bazel", "BUILD.bazel", "BUILD",
                        "WORKSPACE", "WORKSPACE.bazel", ".almond/generated.json")
        if any((root / file).exists() or (root / file).is_symlink() for file in native_files):
            raise SetupError(f"{root} already contains a build project. Run almond project adopt.")
        name = root.name.lower()
        if not name or not name[0].isalnum() or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-._" for char in name):
            raise SetupError("Choose a project directory with a name made of letters, digits, dots, underscores or hyphens.")
        backend = choose(args.backend, "Build backend", BACKENDS)
        cppstd = choose(args.cppstd, "C++ standard", STANDARDS)
        kind = choose(args.kind, "Project type", KINDS)
        if args.managed is not False:
            project = managed_template(root, name, backend, list(dict.fromkeys([backend, *args.also_backend])),
                                       cppstd, kind)
        else:
            project = create_config(root, name, backend, cppstd, kind)
    if project.manifest:
        for backend in args.also_backend:
            project.for_backend(backend)
        generate(root)
        finish_initialization(project, args)
        return
    reference = export_integration(project)
    scaffold(project, reference)
    finish_initialization(enable_managed_requirements(project), args)


def adopt_command(args):
    root = ((args.workspace or Path.cwd()) / (args.path or Path("."))).resolve()
    if args.managed:
        if any((args.backend, args.cppstd, args.kind, args.manage_requirements, args.features)):
            raise SetupError("Declare the project settings in the proposed managed manifest.")
        if args.rollback:
            emit(rollback(root, args.rollback))
            return
        if args.manifest is None:
            raise SetupError("Provide the proposed managed configuration with --manifest.")
        emit(migrate(root, args.manifest.resolve(), args.apply,
                     finish=lambda: finish_initialization(Project.load(root), args, report=False)))
        return
    if args.apply or args.rollback or args.manifest:
        raise SetupError("Migration options require --managed.")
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


def finish_initialization(project, args, *, report=True):
    for feature in args.features:
        enable(project, feature)
    add_ignores(project)
    lock = create_lock(project, offline=args.offline)
    if "bazel" in project.backends:
        ensure_bzlmod_lock(project.for_backend("bazel"), offline=args.offline)
    if report:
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
    report.pop("tools")
    report["lockfiles"] = {"conan": project.root / "conan.lock"}
    if "bazel" in project.backends:
        report["lockfiles"]["bzlmod"] = project.root / "MODULE.bazel.lock"
    emit(report)


def profile_command(args):
    project = Project.load(args.workspace, getattr(args, "backend", None))
    if args.operation == "list":
        emit({"default": project.default_profile, "profiles": asdict(project)["profiles"]})
    elif args.operation == "show":
        name, profile = project.profile(args.name)
        report = {"name": name, **asdict(profile)}
        if args.prepare:
            report.update(project.prepare(name, args))
        emit(report)
    elif args.operation == "add":
        schema = project.manifest["schema"] if project.manifest else None
        mode = args.mode or default_profile_mode(schema, args.name)
        profile = Profile(args.compiler, args.cppstd or project.cppstd, mode, args.runtime)
        add_profile(project, args.name, profile)
        if project.manifest:
            generate(project.root)
    elif args.operation == "default":
        set_default_profile(project, args.name)
        if project.manifest:
            generate(project.root)
