"""Run formatters, linters and API tools on the selected project."""

from pathlib import Path

from almond_build.compile_database import compilation_database
from almond_build.project.project_builder import install_dependencies, xmake_run
from almond_build.project.project_config import Project
from almond_build.resources import asset_root
from almond_build.integrations.tools import DEFAULT_MANIFEST, find_tool, native_call, read_manifest
from almond_build.integrations.windows import SetupError


def register(commands):
    parser = commands.add_parser("quality", help="Format, lint and document the project",
        description="Format, lint and document the project",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    fmt = actions.add_parser("format",
        help="Check project source formatting",
        description="Check project source formatting",
    )
    fmt.add_argument("--fix", action="store_true", help="Write formatter changes to the source files")
    actions.add_parser("lint",
        help="Check project build definitions and source tooling",
        description="Check project build definitions and source tooling",
    )
    analysis = actions.add_parser("analyze",
        help="Run a static analyzer on a compilation database",
        description="Run a static analyzer on a compilation database",
    )
    analysis.add_argument("--tool", default="clang-tidy", help="Analyzer to run, clang-tidy by default")
    analysis.add_argument("--database", type=Path, help="Use this compilation database instead of exporting one")
    analysis.add_argument("--profile", help="Declared profile used to generate compilation information")
    analysis.add_argument("--offline", action="store_true", help="Use available local tools and cached dependencies")
    analysis.add_argument("--target", help="Restrict compilation information to this target")
    docs = actions.add_parser("docs",
        help="Generate API documentation with Doxygen",
        description="Generate API documentation with Doxygen",
    )
    docs.add_argument("--config", type=Path,
        help="Doxygen file relative to the project or absolute. Overrides quality.doxygen_config. "
             "Defaults to the project Doxyfile when neither is specified",
    )
    parser.set_defaults(handler=quality_command)


def quality_config(project, field, fallback, *, explicit=None):
    key = f"quality.{field}_config"
    path = project.tools.select(key, explicit=explicit, fallback=fallback)
    path = project.root / path
    origin = "--config" if explicit is not None else project.tools.sources.get(key)
    if origin and not path.is_file():
        raise SetupError(f"{origin}: {key}: No configuration file at {path}.")
    return path


def quality_command(args):
    project = Project.load(args.workspace)
    quality = asset_root() / "quality"
    manifest = read_manifest(DEFAULT_MANIFEST)
    tools = manifest["quality_tools"]
    root = project.root
    if args.action == "format":
        files = cpp_sources(root)
        if not files:
            return 0
        config = quality_config(project, "clang_format", quality / ".clang-format")
        path = find_tool(project, "clang-format")
        style = f"--style=file:{config}"
        flags = ["-i"] if args.fix else ["--dry-run", "--Werror"]
        return native_call([path, style, *flags, *files], root)
    if args.action == "analyze":
        if args.tool != "clang-tidy":
            raise SetupError(f"Use almond qualify list to select the {args.tool} qualification scenario.")
        files = cpp_sources(root)
        if not files:
            return 0
        config = quality_config(project, "clang_tidy", quality / ".clang-tidy")
        directory = args.database or root / "compile_commands.json"
        if args.database is None and not directory.is_file():
            prepared = project.prepare(args.profile)
            metadata = install_dependencies(project, prepared, offline=args.offline)
            if project.backend == "xmake":
                xmake_run(project, metadata, "f")
            directory = compilation_database(project, prepared, metadata, args.target, offline=args.offline)
        if directory.is_file():
            directory = directory.parent
        path = find_tool(project, args.tool)
        return native_call([path, f"--config-file={config}", "-p", directory, *files], root)
    if args.action == "docs":
        config = quality_config(project, "doxygen", Path("Doxyfile"), explicit=args.config)
        if not config.is_file():
            raise SetupError(f"No Doxygen configuration at {config}.")
        return native_call([find_tool(project, "doxygen", tools), config], root)

    python = [path for path in (root / "conanfile.py",) if path.is_file()]
    lua = [path for path in (root / "xmake.lua",) if path.is_file()]
    bazel = [path for path in (root / "BUILD.bazel", root / "MODULE.bazel") if path.is_file()]
    for name, arguments, files in (
        ("ruff", ("check", "--config"), python),
        ("stylua", ("--check", "--config-path"), lua),
        ("buildifier", ("-mode=check",), bazel),
    ):
        if files:
            if name in {"ruff", "stylua"}:
                arguments = (*arguments, quality_config(project, name, quality / f"{name}.toml"))
            status = native_call([find_tool(project, name, tools), *arguments, *files], root)
            if status:
                return status
    return 0


def cpp_sources(root):
    directories = (root / "src", root / "include", root / "tests")
    suffixes = {".cpp", ".cxx", ".cc", ".cppm", ".h", ".hpp", ".ixx"}
    return sorted(path for directory in directories if directory.is_dir()
                  for path in directory.rglob("*") if path.is_file() and path.suffix.lower() in suffixes)
