"""Record one CPU frame and its Vulkan dispatch through a local Tracy collector."""

import argparse
import json
import socket
import subprocess
import sys
from pathlib import Path

from numerical_fixture import graph_flags
from verify_vulkan import build_probe_shader, check_compute, compile_probe, values, vulkan_sdk
from verify_windows import verify_pdb

from almond_build.integrations.conan_graph import package_records, read_json, run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.spirv import add_shader_arguments, external_tool
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


def verify(args, windows):
    sdk = vulkan_sdk(args.vulkan_sdk)
    collector = external_tool("tracy-capture.exe", args.collector)
    inspector = external_tool("inspect-tracy-gpu.exe", args.inspector)
    graph = read_json(args.tracy_graph)
    nodes = {key: node for key, node in graph["graph"]["nodes"].items()
             if (node.get("ref") or "").startswith("tracy/0.14.1#")}
    direct = {"graph": {"nodes": nodes}}
    client, = package_records(direct)
    if (client["context"] != "host" or not client["full_reference"]
            or any(client["options"].get(option) != "True" for option in ("enable", "only_localhost", "on_demand"))
            or client["options"].get("shared") != "False"):
        raise SetupError("Select the qualified static Tracy 0.14.1 host package with localhost and on-demand enabled.")
    compile_flags, link_flags, _ = graph_flags(direct, {"tracy": {"tracyclient"}})
    selected = configuration(windows, "msvc", 20, "profile", None)
    binary, env = compile_probe(windows, selected, sdk, args.work / "native",
                                [*compile_flags, "/DALMOND_QUAL_TRACY"], link_flags)
    llvm = Path(windows["clang_cl"]["path"]).parent
    symbol = verify_pdb(binary, binary.with_suffix(".pdb"), llvm, args.work, env)
    module = args.work / "tracy.spv"
    shader = build_probe_shader(args, module)

    trace = args.work / "dispatch.tracy"
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    with subprocess.Popen([binary, "--shader", module], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          cwd=args.work, env={**env, "TRACY_PORT": str(port)}) as child:
        try:
            run_logged([collector, "-o", trace, "-a", "127.0.0.1", "-p", port, "-s", 12],
                       args.work / "capture.log", cwd=args.work, env=env, timeout=40)
            stdout, stderr = child.communicate(timeout=20)
            (args.work / "run.log").write_bytes(stdout + stderr)
            if child.returncode:
                raise SetupError(f"The instrumented Vulkan client exited with {child.returncode}.")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=15)
    result = values(stdout.decode("utf-8", errors="replace"))
    check_compute(result, 7)
    analysis = run_logged([inspector, trace], args.work / "inspect.log", cwd=args.work, env=env, timeout=30)
    zones = json.loads(analysis.stdout)
    if (zones["cpu_zones"] != 1 or zones["gpu_zones"] != 1 or zones["gpu_zones_in_cpu_frame"] != 1
            or zones["frames"] != 1 or zones["cpu_ns"] <= 0 or zones["gpu_ns"] <= 0):
        raise SetupError(f"The trace did not correlate the GPU dispatch and CPU frame: {zones}")
    write_json(args.work / "tracy-vulkan.json", {
        "tracy_client": client, "sdk": sdk["version"], "configuration": selected,
        "binary": str(binary), "binary_sha256": artifact_sha256(binary), "pdb": symbol,
        "trace": str(trace), "trace_sha256": artifact_sha256(trace), "compute": result, "zones": zones,
        "shader": shader,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    add_shader_arguments(parser)
    parser.add_argument("--tracy-graph", type=Path, required=True)
    parser.add_argument("--collector", type=Path, required=True)
    parser.add_argument("--inspector", type=Path, required=True)
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        verify(args, windows)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-tracy-vulkan: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
