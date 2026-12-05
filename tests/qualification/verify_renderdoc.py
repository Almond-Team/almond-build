"""Capture and inspect one headless Vulkan dispatch through an external RenderDoc."""

import argparse
import re
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

from verify_vulkan import build_probe_shader, check_compute, compile_probe, values, vulkan_sdk

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.spirv import add_shader_arguments, external_tool
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


def verify(args, windows):
    root = args.renderdoc_root.resolve() if args.renderdoc_root else None
    cmd = external_tool("renderdoccmd.exe", root / "renderdoccmd.exe" if root else None)
    header = cmd.parent / "renderdoc_app.h"
    if not header.is_file():
        raise SetupError(f"RenderDoc capture requires the application API header {header}.")
    try:
        external_tool("renderdoccmd.exe", args.work / "absent" / "renderdoccmd.exe")
    except SetupError as error:
        unavailable = str(error)
    else:
        raise SetupError("An explicitly missing RenderDoc executable was accepted.")
    sdk = vulkan_sdk(args.vulkan_sdk)
    selected = configuration(windows, "msvc", 20, "release", None)
    binary, env = compile_probe(windows, selected, sdk, args.work / "native",
                                [f"/I{header.parent}", "/DALMOND_QUAL_RENDERDOC"])
    env.pop("VK_LOADER_LAYERS_DISABLE", None)
    path = args.work / "capture.spv"
    shader = build_probe_shader(args, path)
    prefix = args.work / "almond-dispatch.rdc"
    captured = run_logged(
        [cmd, "capture", "-w", "-d", binary.parent, "-c", prefix, binary, "--shader", path, "--capture"],
        args.work / "capture.log", cwd=args.work, env=env, timeout=90,
    )
    check_compute(values(captured.stdout), 7)
    traces = list(args.work.glob("almond-dispatch*.rdc"))
    if len(traces) != 1 or traces[0].stat().st_size == 0:
        raise SetupError("The Vulkan dispatch did not produce exactly one RenderDoc capture.")
    xml = args.work / "dispatch.xml"
    run_logged([cmd, "convert", "-f", traces[0], "-i", "rdc", "-o", xml, "-c", "xml"],
               args.work / "replay.log", cwd=args.work, env=env, timeout=90)
    root_xml = ElementTree.parse(xml).getroot()
    chunks = [node.get("name", "") for node in root_xml.iter("chunk")]
    dispatches = [name for name in chunks if re.search(r"\bvkCmdDispatch\b", name)]
    resources = {"AlmondInput", "AlmondOutput"}
    named = {node.text.strip() for node in root_xml.iter() if node.text and node.text.strip() in resources}
    if len(dispatches) != 1 or named != resources:
        raise SetupError(f"Expected one dispatch and both named buffers in the opened capture: {named}.")
    write_json(args.work / "renderdoc.json", {
        "version": run_logged([cmd, "version"], args.work / "version.log", check=False).stdout.strip(),
        "tool": str(cmd), "absent_tool_diagnostic": unavailable, "configuration": selected, "shader": shader,
        "capture": str(traces[0]), "capture_sha256": artifact_sha256(traces[0]), "replay": str(xml),
        "dispatches": dispatches, "resources": sorted(named), "launch": captured.stdout.strip(),
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    add_shader_arguments(parser)
    parser.add_argument("--renderdoc-root", type=Path)
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        verify(args, windows)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError, ElementTree.ParseError) as error:
        print(f"verify-renderdoc: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
