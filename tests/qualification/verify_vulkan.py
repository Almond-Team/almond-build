"""Build and run standalone Windows Vulkan qualification cases."""

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from numerical_fixture import native_program
from verify_windows import ROOT

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.spirv import add_shader_arguments, compile_spirv, shader_tools
from almond_build.integrations.tools import DEFAULT_MANIFEST, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


SOURCE = ROOT / "examples/qualification/vulkan"
ELEMENTS = 257
INPUT_VALUES = [index * 5 + 2 for index in range(ELEMENTS)]


def fixture_source(args):
    return SOURCE / ("compute.hlsl" if args.dxc else "compute.slang")


def build_probe_shader(args, output):
    source = fixture_source(args)
    return compile_spirv(source, output, shader_tools(args, source), stage="compute")


def vulkan_sdk(override=None):
    root = override or os.environ.get("VULKAN_SDK")
    if not root:
        raise SetupError("Select the Vulkan SDK with --vulkan-sdk or VULKAN_SDK.")
    root = Path(root).resolve()
    header = root / "Include/vulkan/vulkan_core.h"
    loader = root / "Lib/vulkan-1.lib"
    if not header.is_file() or not loader.is_file():
        raise SetupError(f"Vulkan headers or the Windows x64 loader import library are missing in {root}.")
    text = header.read_text(encoding="utf-8")
    version = re.search(r"^#define VK_HEADER_VERSION +([0-9]+)$", text, re.M)
    api = re.search(r"^#define VK_HEADER_VERSION_COMPLETE VK_MAKE_API_VERSION\(\d+, (\d+), (\d+),", text, re.M)
    if not version or not api:
        raise SetupError(f"Cannot read the Vulkan header version from {header}.")
    return {"root": root, "version": ".".join([*api.groups(), version[1]]), "loader_lib": loader}


def verify_shader_build(args):
    source = fixture_source(args)
    tools = shader_tools(args, source)
    directory = args.work / "shaders"
    workload = directory / "workload shader" / source.name
    reference = directory / "unchanged shader" / source.name
    for path in (workload, reference):
        path.parent.mkdir(parents=True)
        shutil.copyfile(source, path)
        if tools.language == "slang":
            shutil.copyfile(SOURCE / "workload_math.slang", path.with_name("workload_math.slang"))
    first = directory / "workload.spv"
    other = directory / "unchanged.spv"
    initial = compile_spirv(workload, first, tools, stage="compute")
    initial_other = compile_spirv(reference, other, tools, stage="compute")
    unchanged = compile_spirv(workload, first, tools, stage="compute")
    edit = workload.with_name("workload_math.slang") if tools.language == "slang" else workload
    if str(edit) not in initial["dependencies"]:
        raise SetupError(f"The shader dependency list omitted {edit}.")
    original = edit.read_text(encoding="utf-8")
    if original.count("+ 7u") != 1:
        raise SetupError("Unexpected qualification shader source at the incremental edit point.")
    edit.write_text(original.replace("+ 7u", "+ 19u"), encoding="utf-8")
    edited = compile_spirv(workload, first, tools, stage="compute")
    untouched = compile_spirv(reference, other, tools, stage="compute")
    if (unchanged["rebuilt"] or untouched["rebuilt"] or not edited["rebuilt"]
            or edited["spirv_sha256"] == initial["spirv_sha256"]
            or initial_other["spirv_sha256"] != untouched["spirv_sha256"]):
        raise SetupError(f"Editing one {tools.language} dependency did not rebuild just the expected SPIR-V.")
    return other, first, {
        "language": tools.language, "edited_source": str(edit),
        "initial": initial, "edited": edited, "unchanged": untouched,
    }


def values(output):
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def environment(env, sdk):
    layer_environment = {key: value for key, value in env.items()
                         if key.upper() not in ("VK_INSTANCE_LAYERS", "VK_LOADER_LAYERS_ENABLE", "VK_LAYER_PATH")}
    return {**layer_environment, "VK_LAYER_PATH": str(sdk["root"] / "Bin"),
            "VK_LOADER_LAYERS_DISABLE": "~implicit~"}


def compile_probe(windows, selected, sdk, work, extra=(), link=()):
    binary, env = native_program(
        windows, selected, [SOURCE / "compute.cpp"], work,
        cc_flags=[f"/I{sdk['root'] / 'Include'}", *extra], link_flags=[sdk["loader_lib"], *link],
    )
    return binary, environment(env, sdk)


def check_compute(data, addend, validation=False):
    result = [value * 3 + addend for value in INPUT_VALUES]
    fields = {
        "result": "pass", "validation": str(int(validation)), "validation_errors": "0",
        "operation": "u32_multiply_add", "elements": str(ELEMENTS), "max_absolute_error": "0",
        "checksum": str(sum(result)),
    }
    if any(data.get(key) != expected for key, expected in fields.items()):
        raise SetupError(f"Vulkan compute result does not match the CPU reference: {data}")
    bits, flags = int(data["timestamp_valid_bits"]), int(data["queue_flags"])
    period, ticks, duration = float(data["timestamp_period_ns"]), int(data["gpu_ticks"]), float(data["gpu_ns"])
    start, end = int(data["gpu_start_tick"]), int(data["gpu_end_tick"])
    if not (0 < bits <= 64 and flags & 2 and period > 0 and ticks > 0 and duration > 0
            and (end - start) % (1 << bits) == ticks
            and abs(duration - period * ticks) < max(1.0, duration * 0.00001)
            and int(data["cpu_submit_ns"]) > 0 and int(data["cpu_wait_ns"]) >= 0):
        raise SetupError(f"Unsupported queue timestamps or invalid Vulkan timings: {data}")
    return result


def run_compute(binary, env, shader_path, addend, log, *, validation=False):
    result = run_logged(
        [binary, "--shader", shader_path, "--addend", addend, *(["--validation"] if validation else [])],
        log, env=env, timeout=60,
    )
    data = values(result.stdout)
    reference = check_compute(data, addend, validation)
    if validation and ("vulkan_loader: Loader Message    VK_LAYER_KHRONOS_validation" not in result.stderr
                       or "vulkan_validation:" not in result.stderr):
        raise SetupError(f"The validation layer did not report its activation in {log}.")
    return {**data, "reference": {"input": INPUT_VALUES, "output": reference, "max_absolute_error": 0}}


def unavailable(binary, env, work):
    result = run_logged([binary, "--vendor", "0xffff"], work / "unavailable.log", env=env, check=False, timeout=60)
    if result.returncode != 3 or "vulkan_device_unavailable:" not in result.stderr:
        raise SetupError("The missing GPU provider did not produce the expected named refusal.")
    return {"status": "unavailable", "policy": "error", "reason": result.stderr.strip()}


def verify(args, windows):
    sdk = vulkan_sdk(args.vulkan_sdk)
    selected = configuration(windows, "msvc", 20, "release", None)
    initial, edited, shaders = verify_shader_build(args)
    binary, env = compile_probe(windows, selected, sdk, args.work / "native")
    info = run_logged([binary], args.work / "vulkan-loader.log", env=env, timeout=60)
    device = values(info.stdout)
    if device.get("result") != "pass" or not all(device.get(field) for field in ("loader", "device", "driver")):
        raise SetupError("The Vulkan loader probe did not create its native device.")
    ordinary = run_compute(binary, env, initial, 7, args.work / "compute.log")
    validated = run_compute(binary, env, edited, 19, args.work / "validation.log", validation=True)
    vma_header = sdk["root"] / "Include/vma/vk_mem_alloc.h"
    if not vma_header.is_file():
        raise SetupError(f"The optional VMA qualification requires {vma_header}.")
    allocated, allocated_env = compile_probe(windows, selected, sdk, args.work / "vma", ["/DALMOND_QUAL_VMA"])
    vma = run_compute(allocated, allocated_env, initial, 7, args.work / "vma.log", validation=True)
    if vma["vma_live_allocations"] != "2" or vma["vma_released_allocations"] != "0":
        raise SetupError("VMA did not release its two test buffers.")
    missing = unavailable(binary, env, args.work)
    report = {"configuration": selected, "sdk_root": str(sdk["root"]), "sdk": sdk["version"],
              "os": list(sys.getwindowsversion()[:3]), "device": device,
              "shaders": shaders, "compute": ordinary, "validation": validated, "vma": vma,
              "missing_provider": missing,
              "operation_matrix": [
                  {"api": "Vulkan", "operation": ordinary["operation"], "sdk": sdk["version"],
                   "device": device["device"], "driver": device["driver"],
                   "compiled": True, "native_execution": "passed"},
                  {"api": "Vulkan", "operation": ordinary["operation"], "sdk": sdk["version"],
                   "device": "vendor 0xffff", "driver": None, "compiled": True,
                   "native_execution": missing["status"], "reason": missing["reason"]},
              ]}
    write_json(args.work / "vulkan.json", report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    add_shader_arguments(parser)
    parser.add_argument("--shader-only", action="store_true", help="Compile and validate without a native GPU run")
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        if args.shader_only:
            _, _, shaders = verify_shader_build(args)
            write_json(args.work / "vulkan-shaders.json", shaders)
        else:
            windows = discover_profile_environment(args, read_manifest(args.manifest))
            verify(args, windows)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-vulkan: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
