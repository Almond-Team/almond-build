"""Reproduce the selected project's native build action for a generated solution."""

import argparse
import sys
from pathlib import Path

from almond_build.integrations.conan_graph import read_json
from almond_build.integrations.configuration import workspace_write_lock
from almond_build.project.project_builder import (
    bazel_run, dependency_metadata, install_dependencies, xmake_output_directory, xmake_output_matches, xmake_run,
)
from almond_build.project.project_config import Project
from almond_build.project.tool_settings import xmake_flags
from almond_build.integrations.windows import SetupError
from almond_build.integrations.xmake_config import run_prepared_xmake


def run_action(project, args):
    prepared = project.prepare(args.profile)
    if prepared["configuration"]["key"] != args.expected:
        raise SetupError("This solution's profile changed. Regenerate the solution.")
    if not args.arguments:
        raise SetupError("A native build action is required.")
    operation, *arguments = args.arguments
    expected = getattr(args, "expected_xmake_builddir", None)
    if args.backend == "xmake" and (requested := xmake_output_directory(project, prepared)) is not None:
        if expected is None or expected.resolve() != requested:
            raise SetupError("This solution's Xmake output directory changed. Regenerate the solution.")
    if operation == "clean" or project.manifest:
        metadata = dependency_metadata(project, prepared, check_xmake_workdir=False)
    else:
        metadata = install_dependencies(project, prepared, offline=True)
    if args.backend == "xmake":
        saved = Path(read_json(metadata / "almond-toolchain.json")["builddir"]).resolve()
        if not xmake_output_matches(project, prepared, metadata) or (expected and saved != expected.resolve()):
            raise SetupError("This solution's Xmake output directory changed. Regenerate the solution.")
        if project.manifest and operation == "clean":
            arguments = [value for value in arguments if value not in {"-a", "--all"}]
        configured_by_ide = {"f", "config"} if project.manifest else {"clean"}
        if operation not in configured_by_ide:
            xmake_run(project, metadata, "f")
        return run_prepared_xmake(metadata, [operation, *xmake_flags(project.tools, operation), *arguments], project.root)
    if operation == "rebuild":
        bazel_run(project, prepared, metadata, "clean", offline=True, output_root=args.output_user_root)
        operation = "build"
    result = bazel_run(project, prepared, metadata, operation, arguments, offline=True,
                       output_root=args.output_user_root)
    print(result.stdout, end="")
    print(result.stderr, end="", file=sys.stderr)
    return result.returncode


def main():
    # IDE build hosts can redirect output to a legacy Windows code page.
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.stderr.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--expected", required=True)
    parser.add_argument("--output-user-root", type=Path)
    parser.add_argument("--expected-xmake-builddir", type=Path)
    parser.add_argument("backend", choices=("xmake", "bazel"))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        project = Project.load(args.workspace, args.backend)
        name, _ = project.profile(args.profile)
        with workspace_write_lock(project.root / "build/ide-actions" / args.backend / name, timeout=300):
            return run_action(project, args)
    except (OSError, ValueError, SetupError) as error:
        print(f"almond IDE: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
