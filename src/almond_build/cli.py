"""Command-line entry point for Almond Build."""

import argparse
import sys
from pathlib import Path

from .commands import (
    cli_build, cli_compile, cli_dependencies, cli_environment, cli_ide, cli_package, cli_performance, cli_project,
    cli_quality, cli_test, cli_tools,
)
from .resources import package_version
from almond_build.integrations.windows import SetupError


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="almond", description="Prepare, build, test, and package C++ projects with Conan and Xmake or Bazel.",
        epilog="Example: almond --workspace ./demo build project. Run almond COMMAND --help for command options.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {package_version()}",
                        help="Print the installed Almond Build version and exit")
    parser.add_argument("--workspace", type=Path,
                        help="Start project discovery at this directory instead of the current directory")
    commands = parser.add_subparsers(dest="command")
    cli_environment.register(commands)
    cli_project.register(commands)
    cli_dependencies.register(commands)
    cli_build.register(commands)
    cli_compile.register(commands)
    cli_ide.register(commands)
    cli_test.register(commands)
    cli_quality.register(commands)
    cli_performance.register(commands)
    cli_package.register(commands)
    cli_tools.register(commands)
    try:
        args = parser.parse_args(argv)
        if args.command:
            return args.handler(args)
    except (OSError, ValueError, SetupError) as error:
        print(f"almond: {error}", file=sys.stderr)
        return 1
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
