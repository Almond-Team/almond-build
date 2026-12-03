"""Run formatters, linters and API tools on the selected project."""

from pathlib import Path

from .cli_compile import compilation_database
from .cli_tools import find_tool, native_call
from .project_builder import install_dependencies, xmake_run
from .project_config import Project
from .resources import resource_root
from .tools import read_manifest
from .windows import SetupError


def register(commands):
    parser = commands.add_parser("quality", help="Format, lint and document the project")
    actions = parser.add_subparsers(dest="action", required=True)
    fmt = actions.add_parser("format")
    fmt.add_argument("--fix", action="store_true")
    actions.add_parser("lint")
    analysis = actions.add_parser("analyze")
    analysis.add_argument("--tool", default="clang-tidy")
    analysis.add_argument("--database", type=Path)
    analysis.add_argument("--profile")
    analysis.add_argument("--offline", action="store_true")
    analysis.add_argument("--target")
    docs = actions.add_parser("docs")
    docs.add_argument("--config", type=Path, default=Path("Doxyfile"))
    parser.set_defaults(handler=quality_command)


def quality_command(args):
    project = Project.load(args.workspace)
    resources = resource_root()
    manifest = read_manifest(resources / "config/windows-tools.json")
    tools = manifest["quality_tools"]
    root = project.root
    if args.action == "format":
        files = cpp_sources(root)
        if not files:
            return 0
        path = find_tool(project, "clang-format")
        style = f"--style=file:{resources / 'quality/.clang-format'}"
        flags = ["-i"] if args.fix else ["--dry-run", "--Werror"]
        return native_call([path, style, *flags, *files], root)
    if args.action == "analyze":
        if args.tool != "clang-tidy":
            raise SetupError(f"Use almond qualify list to select the {args.tool} qualification scenario.")
        files = cpp_sources(root)
        if not files:
            return 0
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
        return native_call([path, f"--config-file={resources / 'quality/.clang-tidy'}", "-p", directory, *files], root)
    if args.action == "docs":
        config = root / args.config
        if not config.is_file():
            raise SetupError(f"No Doxygen configuration at {config}.")
        return native_call([find_tool(project, "doxygen", tools), config], root)

    python = [path for path in (root / "conanfile.py",) if path.is_file()]
    lua = [path for path in (root / "xmake.lua",) if path.is_file()]
    bazel = [path for path in (root / "BUILD.bazel", root / "MODULE.bazel") if path.is_file()]
    for name, arguments, files in (
        ("ruff", ("check", "--config", resources / "quality/ruff.toml"), python),
        ("stylua", ("--check", "--config-path", resources / "quality/stylua.toml"), lua),
        ("buildifier", ("-mode=check",), bazel),
    ):
        if files:
            status = native_call([find_tool(project, name, tools), *arguments, *files], root)
            if status:
                return status
    return 0


def cpp_sources(root):
    directories = (root / "src", root / "include", root / "tests")
    suffixes = {".cpp", ".cxx", ".cc", ".cppm", ".h", ".hpp", ".ixx"}
    return sorted(path for directory in directories if directory.is_dir()
                  for path in directory.rglob("*") if path.is_file() and path.suffix.lower() in suffixes)
