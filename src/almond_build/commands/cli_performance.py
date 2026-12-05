"""Launch the available benchmark and profiling operations."""

import argparse
import sys
import subprocess
import uuid
from pathlib import Path

from .arguments import without_separator
from .output import emit
from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.project.project_builder import bazel_run, install_dependencies, xmake_run
from almond_build.project.project_config import Project
from almond_build.integrations.symbols import pdb_identity
from almond_build.integrations.tools import artifact_sha256, find_tool, native_call
from almond_build.integrations.windows import SetupError


def register(commands):
    perf = commands.add_parser("perf", help="Run benchmarks and performance diagnostics")
    actions = perf.add_subparsers(dest="action", required=True)
    bench = actions.add_parser("bench")
    bench_actions = bench.add_subparsers(dest="operation", required=True)
    for verb in ("run", "baseline", "report", "prepare-report", "prepare", "probe", "publish"):
        command = bench_actions.add_parser(verb)
        command.add_argument("arguments", nargs=argparse.REMAINDER)
    profile = actions.add_parser("profile")
    profile_actions = profile.add_subparsers(dest="operation", required=True)
    for verb in ("capture", "report"):
        command = profile_actions.add_parser(verb)
        if verb == "capture":
            command.add_argument("--binary", type=Path)
            command.add_argument("--pdb", type=Path)
            command.add_argument("--output", type=Path)
            command.add_argument("--wpr", type=Path)
            command.add_argument("--timeout", type=float, help="Stop the workload after this many seconds")
        command.add_argument("arguments", nargs=argparse.REMAINDER)
    optimize = actions.add_parser("optimize")
    optimize.add_argument("mode", choices=("lto", "pgo", "spgo"))
    optimize.add_argument("--profile")
    optimize.add_argument("--target")
    optimize.add_argument("--offline", action="store_true")
    perf.set_defaults(handler=perf_command)

    inspect = commands.add_parser("inspect", help="Inspect compiler outputs")
    actions = inspect.add_subparsers(dest="action", required=True)
    for action in ("binary", "symbols"):
        tool = actions.add_parser(action)
        tool.add_argument("path")
    ir = actions.add_parser("ir")
    ir.add_argument("--target", default="ir")
    ir.add_argument("--profile")
    ir.add_argument("--offline", action="store_true")
    inspect.set_defaults(handler=inspect_command)


def perf_command(args):
    project = Project.load(args.workspace)
    if args.action == "bench":
        tool = "bencher_history" if args.operation in {"prepare", "probe", "publish"} else "benchmarks"
        local = ["--request-only"] if args.operation == "probe" else []
        return native_call([sys.executable, "-B", "-m", f"almond_build.integrations.{tool}", args.operation,
                            *local, *without_separator(args.arguments)], project.root)
    if args.action == "profile":
        arguments = without_separator(args.arguments)
        if args.operation == "report":
            return native_call([sys.executable, "-B", "-m", "almond_build.integrations.profile_report", *arguments], project.root)
        if args.binary:
            return capture_cpu(project, args, arguments)
        if not arguments:
            raise SetupError("Select --binary to profile a process or pass WPR arguments after --.")
        return native_call([args.wpr or find_tool(project, "wpr"), *arguments], project.root)
    return native_target(project, args.profile, args.target or f"optimize-{args.mode}", args.offline)


def capture_cpu(project, args, arguments):
    executable = args.binary.resolve(strict=True)
    pdb = (args.pdb or executable.with_suffix(".pdb")).resolve(strict=True)
    output = args.output.resolve() if args.output else project.root / "build/perf" / f"wpr-{uuid.uuid4().hex[:12]}"
    output.mkdir(parents=True, exist_ok=False)
    wpr = args.wpr.resolve() if args.wpr else find_tool(project, "wpr")
    binary_hash, symbol_hash = artifact_sha256(executable), artifact_sha256(pdb)
    codeview = run_logged([find_tool(project, "llvm-readobj"), "--coff-debug-directory", executable],
                         output / "codeview.log").stdout
    summary = run_logged([find_tool(project, "llvm-pdbutil"), "dump", "-summary", pdb],
                        output / "symbols.log").stdout
    identity = pdb_identity(executable, pdb, codeview, summary)
    trace = output / "cpu.etl"
    before = run_logged([wpr, "-status"], output / "wpr-before.log")
    if "not recording" not in before.stdout.casefold():
        raise SetupError(f"WPR already has a recording. See {output / 'wpr-before.log'}.")
    run_logged([wpr, "-start", "CPU", "-filemode"], output / "wpr-start.log")
    try:
        with (output / "program.log").open("wb") as log:
            with subprocess.Popen([executable, *arguments], cwd=project.root, stdout=log,
                                  stderr=subprocess.STDOUT) as process:
                try:
                    status = process.wait(timeout=args.timeout)
                except subprocess.TimeoutExpired as error:
                    process.kill()
                    raise SetupError(f"Profiling workload exceeded {args.timeout:g} seconds: {executable}.") from error
    finally:
        stopped = run_logged([wpr, "-stop", trace], output / "wpr-stop.log", check=False, timeout=120)
        if stopped.returncode:
            run_logged([wpr, "-cancel"], output / "wpr-cancel.log", check=False)
            raise SetupError(f"WPR could not save its recording. See {output / 'wpr-stop.log'}.")
    if artifact_sha256(executable) != binary_hash or artifact_sha256(pdb) != symbol_hash:
        raise SetupError("The EXE or PDB changed during WPR recording.")
    record = output / "wpr.json"
    write_json(record, {"trace": str(trace), "trace_sha256": artifact_sha256(trace), "executable": str(executable),
                        "binary_sha256": binary_hash, "pdb": identity, "pdb_sha256": symbol_hash,
                        "process_id": process.pid, "exit_code": status, "working_directory": str(project.root)})
    emit({"record": record, "exit_code": status})
    return status


def inspect_command(args):
    project = Project.load(args.workspace)
    if args.action == "ir":
        return native_target(project, args.profile, args.target, args.offline)
    if args.action == "binary":
        tool, flags = "llvm-readobj", ("--file-headers", "--sections", "--coff-imports")
    elif args.path.lower().endswith(".pdb"):
        tool, flags = "llvm-pdbutil", ("dump", "-summary")
    else:
        tool, flags = "llvm-nm", ()
    return native_call([find_tool(project, tool), *flags, args.path], project.root)


def native_target(project, profile, target, offline):
    prepared = project.prepare(profile)
    metadata = install_dependencies(project, prepared, offline=offline)
    if project.backend == "xmake":
        xmake_run(project, metadata, "f")
        result = xmake_run(project, metadata, "build", ("-y", target))
    else:
        label = f"//:{target}" if not target.startswith(("//", "@")) else target
        result = bazel_run(project, prepared, metadata, "build", (label,), offline=offline)
    print(result.stdout or result.stderr, end="")
    return result.returncode
