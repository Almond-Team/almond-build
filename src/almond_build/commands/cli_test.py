"""Use the project's declared tests and instrumentation profiles."""

import argparse
import sys
import uuid
from dataclasses import replace
from pathlib import Path

from .arguments import without_separator
from almond_build.integrations.conan_graph import run_logged
from almond_build.integrations.instrumentation import DIAGNOSTIC_MODES
from almond_build.project.project_builder import bazel_run, install_dependencies, native_target, xmake_run
from almond_build.project.project_config import BACKENDS, Project
from almond_build.integrations.windows import SetupError


def register(commands):
    parser = commands.add_parser("test", help="Run the project's tests and diagnostics",
        description="Run the project's tests and diagnostics",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("list", "run", "sanitize", "fuzz"):
        summary = {
            "list": "List the tests available in the selected build profile",
            "run": "Build and run tests for the selected configuration",
            "sanitize": "Build and run tests with the selected instrumentation",
            "fuzz": "Build and run a fuzzing target",
        }[action]
        command = actions.add_parser(action, help=summary, description=summary)
        settings(command)
        if action in {"run", "sanitize"}:
            command.add_argument("--filter", help="Restrict execution to tests matching this filter")
        if action == "sanitize":
            command.add_argument("--kind", choices=tuple(DIAGNOSTIC_MODES), required=True,
                help="Diagnostic instrumentation to enable for the test build",
            )
        if action == "fuzz":
            command.add_argument("--target", required=True, help="Name of the fuzzing target")
            command.add_argument("arguments", nargs=argparse.REMAINDER,
                help="Arguments to pass to the fuzzing executable after --",
            )
    coverage = actions.add_parser("coverage",
        help="Collect or report coverage for instrumented binaries",
        description="Collect or report coverage for instrumented binaries",
    )
    coverage_actions = coverage.add_subparsers(dest="operation", required=True)
    collect = coverage_actions.add_parser("run",
        help="Run coverage tests or describe an instrumented executable",
        description="Run coverage tests or describe an instrumented executable",
    )
    settings(collect)
    collect.add_argument("--binary", type=Path, help="Collect an input manifest for this instrumented executable")
    collect.add_argument("--output", type=Path, help="Path for the generated coverage input manifest")
    collect.add_argument("arguments", nargs=argparse.REMAINDER,
        help="Arguments forwarded to the coverage runner after --",
    )
    report = coverage_actions.add_parser("report",
        help="Generate a coverage report from collected inputs",
        description="Generate a coverage report from collected inputs",
    )
    report.add_argument("arguments", nargs=argparse.REMAINDER,
        help="Arguments for the coverage report helper after --",
    )
    parser.set_defaults(handler=test_command)


def settings(parser):
    parser.add_argument("--profile", help="Declared profile to use. Defaults to [project].default_profile")
    parser.add_argument("--backend", choices=BACKENDS, help="Backend to use. Defaults to [project].backend")
    parser.add_argument("--offline", action="store_true", help="Use available local tools and cached dependencies")
    parser.add_argument("--build-missing", action="store_true",
        help="Allow Conan to build missing dependency binaries",
    )


def test_command(args):
    project = Project.load(args.workspace, getattr(args, "backend", None))
    if args.action == "coverage" and args.operation == "report":
        command = [sys.executable, "-B", "-m", "almond_build.integrations.llvm_coverage",
                   *without_separator(args.arguments)]
        result = run_logged(command, project.root / "build/test/coverage-report.log", cwd=project.root)
    elif args.action == "coverage" and args.binary:
        prepared = prepare_tests(project, args.profile, "coverage")
        directory = project.root / "build/test" / f"coverage-{uuid.uuid4().hex[:12]}"
        output = args.output.resolve() if args.output else directory
        command = [sys.executable, "-B", "-m", "almond_build.integrations.llvm_coverage", "--collect",
                   "--binary", args.binary.resolve(), "--selection", prepared["profiles"]["selection"],
                   "--output", output, "--", *without_separator(args.arguments)]
        result = run_logged(command, directory.with_suffix(".log"), cwd=project.root)
    else:
        if args.action == "coverage" and (args.output or args.arguments):
            raise SetupError("Select --binary to collect a coverage input manifest with arguments or --output.")
        result = test_project(project, args)
    print(result.stdout or result.stderr, end="")
    return result.returncode


def prepare_tests(project, name, mode):
    if project.manifest and mode:
        if name is None:
            candidates = [profile for profile, values in project.profiles.items() if values.mode == mode]
            if len(candidates) == 1:
                name = candidates[0]
        name, profile = project.profile(name)
        if profile.mode != mode:
            raise SetupError(f"Select a profile with mode {mode} from almond.toml.")
        return project.prepare(name)
    name, profile = project.profile(name)
    if mode:
        project = replace(project, profiles={**project.profiles, name: replace(profile, mode=mode)})
    return project.prepare(name)


def test_project(project, args):
    mode = args.kind if args.action == "sanitize" else "coverage" if args.action == "coverage" else None
    prepared = prepare_tests(project, args.profile, mode)
    metadata = install_dependencies(project, prepared, offline=args.offline, build_missing=args.build_missing)
    target = native_target(project, prepared, args.target) if args.action == "fuzz" else None
    if project.backend == "xmake":
        xmake_run(project, metadata, "f")
        if args.action == "list":
            return xmake_run(project, metadata, "show", ("-l", "testlist"))
        if args.action == "fuzz":
            xmake_run(project, metadata, "build", ("-y", target))
            return xmake_run(project, metadata, "run", (target, *without_separator(args.arguments)))
        selected = (args.filter,) if getattr(args, "filter", None) else ()
        return xmake_run(project, metadata, "test", ("-y", *selected))
    if args.action == "list":
        return bazel_run(project, prepared, metadata, "query", ('kind(".*_test", //...)',), offline=args.offline)
    if args.action == "fuzz":
        return bazel_run(project, prepared, metadata, "run",
                         (target, "--", *without_separator(args.arguments)), offline=args.offline)
    selected = (f"--test_filter={args.filter}",) if getattr(args, "filter", None) else ()
    return bazel_run(project, prepared, metadata, "test", ("//...", *selected), offline=args.offline)
