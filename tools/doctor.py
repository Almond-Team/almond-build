
"""Report the native Windows toolchain selected for Almond Build."""

import argparse
import json
import sys

if __package__:
    from . import _checkout
else:
    import _checkout

from almond_build.integrations.configuration import (
    add_configuration_arguments, configuration, discover_profile_environment, write_profiles,
)
from almond_build.integrations.tools import (
    PROJECT_ROOT, add_tool_arguments, bazel_command, project_tools, read_manifest, tool_overrides,
)
from almond_build.integrations.windows import SetupError, add_windows_arguments, discover_windows
from almond_build.project.project_config import Project, workspace_root


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    add_tool_arguments(parser)
    add_configuration_arguments(parser)
    parser.add_argument("--toolchain-only", action="store_true", help="Skip build utility discovery")
    args = parser.parse_args(argv)
    try:
        manifest = read_manifest(args.manifest) if args.write_profiles or not args.toolchain_only else None
        root = workspace_root(required=False)
        project = Project.load(root) if root is not None else None
        windows = project.tools.windows_options(args) if project else args
        report = discover_profile_environment(windows, manifest) if args.write_profiles else discover_windows(windows)
        if args.write_profiles:
            selected = configuration(report, args.compiler, args.cppstd, args.mode, args.runtime,
                                     args.instrument_package)
            report["configuration"] = selected
            report["profiles"] = write_profiles(args.profile_dir or PROJECT_ROOT / "build/conan", selected, report)
        if not args.toolchain_only:
            entries = manifest["tools"]
            report["tools"] = project_tools(project, entries, args.cache_dir, tool_overrides(args.tool, entries))
            report["bazel_command"] = bazel_command(report["tools"], args.cache_dir, entries.get("bazel"))
    except (SetupError, OSError, ValueError) as error:
        print(f"doctor: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return int(any(row["path"] is None for row in report.get("tools", {}).values()))


if __name__ == "__main__":
    sys.exit(main())
