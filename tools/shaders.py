"""Prepare Slang and compile Vulkan shaders to validated SPIR-V."""

import argparse
import subprocess
import sys
from pathlib import Path

if __package__:
    from . import _checkout
else:
    import _checkout

from almond_build.integrations.spirv import add_shader_arguments, compile_spirv, shader_tools, slang_entry
from almond_build.integrations.tools import DEFAULT_CACHE, DEFAULT_MANIFEST, prepare_tools
from almond_build.integrations.windows import SetupError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    actions = parser.add_subparsers(dest="action", required=True)
    prepare = actions.add_parser("prepare", help="Prepare the pinned Slang compiler")
    prepare.add_argument("--shader-cache-dir", type=Path, default=DEFAULT_CACHE)
    prepare.add_argument("--offline", action="store_true")
    compile_shader = actions.add_parser("compile", help="Build and validate a .spv file")
    add_shader_arguments(compile_shader)
    compile_shader.add_argument("source", type=Path)
    compile_shader.add_argument("-o", "--output", type=Path, required=True)
    compile_shader.add_argument("--entry", default="main")
    compile_shader.add_argument("--stage")
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            entries = {"slangc": slang_entry(args.manifest)}
            selected = prepare_tools(entries, args.shader_cache_dir, {}, offline=args.offline)["slangc"]
            if not selected["path"]:
                raise SetupError(" ".join(selected["diagnostics"]))
            print(selected["path"])
        else:
            result = compile_spirv(args.source, args.output, shader_tools(args, args.source),
                                   entry=args.entry, stage=args.stage)
            print(f"{'Built' if result['rebuilt'] else 'Up to date'} {args.output.resolve()}")
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"shaders: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
