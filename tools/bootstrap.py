
"""Prepare the pinned tools for a Windows workspace."""

import argparse
import json
import sys

if __package__:
    from . import _checkout
else:
    import _checkout

from almond_build.integrations.configuration import discover_profile_environment
from almond_build.integrations.tools import (
    add_tool_arguments, bazel_command, prepare_tools, read_manifest, tool_overrides,
)
from almond_build.integrations.windows import SetupError, add_windows_arguments


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    add_tool_arguments(parser)
    parser.add_argument("--offline", action="store_true", help="Use only installed and cached tools")
    args = parser.parse_args(argv)
    try:
        manifest = read_manifest(args.manifest)
        report = discover_profile_environment(args, manifest)
        entries = manifest["tools"]
        report["tools"] = prepare_tools(
            entries, args.cache_dir, tool_overrides(args.tool, entries), offline=args.offline,
        )
        command = bazel_command(report["tools"], args.cache_dir, entries.get("bazel"))
        report["bazel_command"] = command
        if command and command["kind"] == "bazelisk":
            report["bazelisk_home"] = command["environment"]["BAZELISK_HOME_WINDOWS"]
    except (SetupError, OSError, ValueError) as error:
        print(f"bootstrap: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return int(any(not row["path"] for row in report["tools"].values()))


if __name__ == "__main__":
    sys.exit(main())
