"""Reproduce the selected project's native build action for a generated solution."""

import argparse
import sys
from pathlib import Path

from almond_build.project_builder import bazel_run, dependency_metadata, install_dependencies, xmake_run
from almond_build.project_config import Project
from almond_build.windows import SetupError
from almond_build.xmake_config import run_prepared_xmake


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--expected", required=True)
    parser.add_argument("--output-user-root", type=Path)
    parser.add_argument("backend", choices=("xmake", "bazel"))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        project = Project.load(args.workspace)
        if project.backend != args.backend:
            raise SetupError(f"The workspace now uses {project.backend}. Regenerate the solution.")
        prepared = project.prepare(args.profile)
        if prepared["configuration"]["key"] != args.expected:
            raise SetupError("This solution's profile changed. Regenerate the solution.")
        if not args.arguments:
            raise SetupError("A native build action is required.")
        if args.backend == "xmake":
            operation = args.arguments[0]
            if operation == "clean":
                metadata = dependency_metadata(project, prepared)
            else:
                metadata = install_dependencies(project, prepared, offline=True)
                xmake_run(project, metadata, "f")
            return run_prepared_xmake(metadata, args.arguments, project.root)
        operation, *arguments = args.arguments
        if operation == "clean":
            metadata = dependency_metadata(project, prepared)
        else:
            metadata = install_dependencies(project, prepared, offline=True)
        result = bazel_run(project, prepared, metadata, operation, arguments, offline=True,
                           output_root=args.output_user_root)
        print(result.stdout, end="")
        print(result.stderr, end="", file=sys.stderr)
        return result.returncode
    except (OSError, ValueError, SetupError) as error:
        print(f"almond IDE: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
