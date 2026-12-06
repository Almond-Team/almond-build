"""Run the pinned Bazel through the compatible installed executable or Bazelisk."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from almond_build.integrations.bazel_config import bazel_settings, check_conan_configuration
from almond_build.project.managed_guard import SELECTION, verify_prepared
from almond_build.project.project_config import Project
from almond_build.project.tool_settings import bazel_flags
from almond_build.integrations.tools import (
    add_tool_arguments, bazel_command, project_tools, read_manifest, tool_overrides,
)
from almond_build.integrations.windows import SetupError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_tool_arguments(parser)
    parser.add_argument("--offline", action="store_true", help="Prepare Bazel without downloads")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--output-user-root", type=Path)
    parser.add_argument("--configuration", type=Path, help="selection.json from doctor --write-profiles")
    parser.add_argument("--conan-dir", type=Path, help="Prepared BazelDeps metadata to validate")
    parser.add_argument("--require-lock", action="store_true", help="Use the checked-in Bzlmod lock")
    parser.add_argument("arguments", nargs=argparse.REMAINDER, help="Bazel arguments after --")
    args = parser.parse_args()
    try:
        arguments = args.arguments[1:] if args.arguments[:1] == ["--"] else args.arguments
        project = Project.load(args.workspace) if (args.workspace / "almond.toml").is_file() else None
        if args.require_lock:
            arguments = ["--lockfile_mode=error" if value == "--lockfile_mode=off" else value
                         for value in arguments]
        if project is not None and arguments:
            arguments[1:1] = bazel_flags(project.tools, arguments[0])
        environment = {}
        if args.conan_dir and not args.configuration:
            raise SetupError("--conan-dir requires the requested --configuration.")
        if args.configuration:
            configuration = json.loads(args.configuration.read_text(encoding="utf-8"))
            if args.conan_dir:
                check_conan_configuration(configuration, args.conan_dir)
            flags, environment = bazel_settings(configuration)
            if args.conan_dir:
                if expected := configuration.get("managed"):
                    selection = args.conan_dir / SELECTION
                    verify_prepared(args.workspace, selection, {key: expected[key] for key in
                                                               ("profile", "backend", "options")})
                    environment["ALMOND_MANAGED_SELECTION"] = str(selection.resolve())
                elif (packages := args.conan_dir / "almond-bazel-packages.json").is_file():
                    environment["ALMOND_BAZEL_PACKAGES"] = str(packages)
            if arguments and arguments[0] in {"build", "run", "test", "cquery", "aquery", "info"}:
                separator = arguments.index("--") if "--" in arguments else len(arguments)
                arguments = [*arguments[:separator], *flags, *arguments[separator:]]
        if args.output_user_root:
            arguments.insert(0, f"--output_user_root={args.output_user_root.resolve()}")
        entries = {
            name: entry for name, entry in read_manifest(args.manifest)["tools"].items()
            if name in {"bazel", "bazelisk"}
        }
        if "bazel" not in entries:
            raise SetupError(f"No Bazel version pinned in {args.manifest}.")
        selected = project_tools(
            project, entries, args.cache_dir, tool_overrides(args.tool, entries), prepare=True, offline=args.offline,
        )
        command = bazel_command(selected, args.cache_dir, entries["bazel"])
        if command is None:
            diagnostics = [message for row in selected.values() for message in row["diagnostics"]]
            raise SetupError("\n".join(diagnostics))
        return subprocess.run(
            [command["path"], *arguments], cwd=args.workspace,
            env=os.environ | environment | command["environment"], check=False,
        ).returncode
    except (SetupError, OSError, ValueError) as error:
        print(f"bazel: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
