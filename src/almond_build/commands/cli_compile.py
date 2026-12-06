"""Compile a prepared project and expose native compilation diagnostics."""

import hashlib
import json
import uuid
from pathlib import Path

from .output import emit
from almond_build.compile_database import compilation_database
from almond_build.integrations.conan_graph import run_logged
from almond_build.project.project_builder import bazel_run, dependency_metadata, install_dependencies, native_target, xmake_run
from almond_build.project.project_config import BACKENDS, Project
from almond_build.integrations.spirv import add_shader_arguments, compile_spirv, shader_tools
from almond_build.integrations.tools import DEFAULT_MANIFEST, project_tools, read_manifest
from almond_build.integrations.windows import SetupError


def register(commands):
    parser = commands.add_parser("compile", help="Compile a prepared project and inspect compilation",
        description="Compile a prepared project and inspect compilation",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("project", "database", "trace", "shaders"):
        summary = {
            "project": "Compile the project from its prepared native configuration",
            "database": "Export the compilation database for source analysis",
            "trace": "Generate and collect compiler time traces",
            "shaders": "Compile and validate shader entry points",
        }[action]
        command = actions.add_parser(action, help=summary, description=summary)
        command.add_argument("--profile", help="Declared profile to use. Defaults to [project].default_profile")
        command.add_argument("--backend", choices=BACKENDS, help="Backend to use. Defaults to [project].backend")
        command.add_argument("--offline", action="store_true",
            help="Use available local tools and cached dependencies",
        )
        if action != "project":
            command.add_argument("--target", help="Project target identifier or a native backend target")
        if action == "shaders":
            add_shader_arguments(command)
            command.add_argument("--entry", default="main", help="Shader entry function, main by default")
            command.add_argument("--stage", help="Shader stage, inferred from the source when omitted")
            command.add_argument("--source", type=Path, action="append",
                                 help="Compile this entry-point file relative to the shaders directory; repeatable")
    cache = actions.add_parser("cache",
        help="Inspect the compiler cache of a configuration",
        description="Inspect the compiler cache of a configuration",
    )
    cache.add_argument("operation", choices=("status",), help="Operation to perform on the cache")
    cache.add_argument("--profile", help="Declared profile to use. Defaults to [project].default_profile")
    cache.add_argument("--backend", choices=BACKENDS, help="Backend to use. Defaults to [project].backend")
    cache.set_defaults(offline=False)
    parser.set_defaults(handler=compile_command)


def compile_command(args):
    project = Project.load(args.workspace, args.backend)
    prepared = project.prepare(args.profile)
    if args.action == "cache":
        return cache_status(project)
    if args.action == "shaders" and args.target and args.source:
        raise SetupError("Select a native shader target with --target or source files with --source.")
    if args.action == "shaders" and not args.target:
        return project_shaders(project, args)
    if getattr(args, "target", None):
        args.target = native_target(project, prepared, args.target)
    if args.action == "trace":
        return compile_trace(project, prepared, args)
    metadata = (install_dependencies(project, prepared, offline=args.offline)
                if project.manifest else dependency_metadata(project, prepared))
    if project.manifest and project.backend == "xmake":
        xmake_run(project, metadata, "f")
    if args.action == "database":
        emit({"database": compilation_database(project, prepared, metadata, args.target, offline=args.offline)})
        return 0
    if project.backend == "xmake":
        if args.action == "shaders":
            target = args.target or "shaders"
            result = xmake_run(project, metadata, "build", ("-y", target))
        else:
            result = xmake_run(project, metadata, "build", ("-y",))
    else:
        if args.action == "shaders":
            result = bazel_run(project, prepared, metadata, "build", (args.target or "//:shaders",),
                               offline=args.offline)
        else:
            result = bazel_run(project, prepared, metadata, "build", ("//...",), offline=args.offline)
    print(result.stdout or result.stderr, end="")
    return 0


def project_shaders(project, args):
    root = (project.root / "shaders").resolve()
    suffixes = {".slang", ".hlsl"}
    if args.source:
        sources = list(dict.fromkeys((root / path).resolve() for path in args.source))
        for source in sources:
            if not source.is_relative_to(root) or not source.is_file() or source.suffix.casefold() not in suffixes:
                raise SetupError(f"Expected a .slang or .hlsl entry-point file under {root}: {source}.")
    else:
        sources = sorted(path for path in root.rglob("*") if path.is_file() and path.suffix.casefold() in suffixes)
    if not sources:
        raise SetupError(f"No shaders in {root}. Use --target for a shader target declared by the project.")
    args.manifest = DEFAULT_MANIFEST
    output = project.root / "build/shaders"
    for source in sources:
        destination = output / source.relative_to(root).with_suffix(source.suffix + ".spv")
        tools = shader_tools(args, source, project=project)
        compile_spirv(source, destination, tools, entry=args.entry, stage=args.stage)
    emit({"directory": output, "sources": sources})
    return 0


def compile_trace(project, prepared, args):
    configuration = dict(prepared["configuration"])
    digest = hashlib.sha256(f"{configuration['key']}:compile-trace".encode()).hexdigest()[:16]
    configuration["key"] = configuration["key"].rsplit("-", 1)[0] + "-" + digest
    prepared = {**prepared, "configuration": configuration}
    metadata = install_dependencies(project, prepared, offline=args.offline)
    output = project.root / "build/compile-trace" / digest
    output.mkdir(parents=True, exist_ok=True)
    clang = configuration["compiler"] == "clang-cl"
    if project.backend == "xmake":
        extra = ("--cxxflags=/clang:-ftime-trace",) if clang else ()
        xmake_run(project, metadata, "f", extra, cache_enabled=False)
        build_dir = Path(json.loads((metadata / "almond-toolchain.json").read_text(encoding="utf-8"))["builddir"])
    else:
        build_dir = None

    def build():
        if project.backend == "xmake":
            selected = (args.target,) if args.target else ()
            xmake_run(project, metadata, "build", ("-r", "-y", *selected))
            return build_dir
        selected = args.target or "//..."
        extra = ("--cxxopt=/clang:-ftime-trace",) if clang else ()
        bazel_run(project, prepared, metadata, "build", (*extra, selected), offline=args.offline)
        result = bazel_run(project, prepared, metadata, "info", ("bazel-bin",), offline=args.offline)
        return Path(result.stdout.strip())

    if clang:
        directory = build()
        traces = []
        for path in directory.rglob("*.json"):
            with path.open(encoding="utf-8", errors="replace") as stream:
                if '"traceEvents"' in stream.read(1024):
                    traces.append(path)
        if not traces:
            raise SetupError(f"Clang emitted no time-trace JSON in {directory}.")
        emit({"traces": traces})
        return 0

    vcperf = Path(configuration["compiler_path"]).with_name("vcperf.exe")
    if not vcperf.is_file():
        raise SetupError(f"MSVC Build Insights requires {vcperf}.")
    session = f"almond-{uuid.uuid4().hex[:12]}"
    raw = output / "compile.raw.etl"
    run_logged([vcperf, "/start", "/noadmin", "/level3", session], output / "start.log", timeout=60)
    try:
        if project.backend == "bazel":
            bazel_run(project, prepared, metadata, "clean", offline=args.offline)
        build()
    finally:
        run_logged([vcperf, "/stopnoanalyze", session, raw], output / "stop.log", timeout=60)
    trace = output / "compile.json"
    run_logged([vcperf, "/analyze", "/templates", raw, "/timetrace", trace], output / "analyze.log")
    emit({"trace": trace, "etl": raw})
    return 0

def cache_status(project):
    manifest = read_manifest(DEFAULT_MANIFEST)["optional_tools"]
    cache = project.root / "build/tools"
    found = project_tools(project, {name: manifest[name] for name in ("sccache", "ccache")}, cache)
    for name, tool in found.items():
        if tool["path"]:
            stats = run_logged([tool["path"], "--show-stats"], log=None, cwd=project.root)
            tool["statistics"] = stats.stdout
    emit(found)
    return 0
