"""Verify a pinned VkFFT source release against a CPU DFT on native Vulkan."""

import argparse
import subprocess
import sys
import tarfile
from pathlib import Path

from numerical_fixture import native_program
from verify_vulkan import SOURCE, environment, values, vulkan_sdk

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


VERSION = "1.3.4"
SHA256 = "b61055393adb3adc79009fe12401cbfbbdfba584e665e9c35fcbf4b32fb31f30"
GLSLANG_LIBS = ("glslang", "MachineIndependent", "GenericCodeGen", "OSDependent",
                "SPIRV", "SPIRV-Tools-opt", "SPIRV-Tools", "glslang-default-resource-limits")


def verify(args, windows):
    digest = artifact_sha256(args.archive)
    if digest != SHA256:
        raise SetupError(f"Expected the pinned VkFFT {VERSION} archive, got {digest}.")
    source = args.work / "source"
    source.mkdir()
    with tarfile.open(args.archive) as tar:
        tar.extractall(source, filter="data")
    include = source / f"VkFFT-{VERSION}/vkFFT"
    sdk = vulkan_sdk(args.vulkan_sdk)
    selected = configuration(windows, "msvc", 20, "release", None)
    libraries = [sdk["root"] / "Lib" / f"{name}.lib" for name in GLSLANG_LIBS]
    missing = [library.name for library in libraries if not library.is_file()]
    if missing:
        raise SetupError(f"The VkFFT qualification needs these Vulkan SDK glslang libraries: {', '.join(missing)}.")
    binary, env = native_program(
        windows, selected, [SOURCE / "fft.cpp"], args.work / "native",
        cc_flags=[f"/I{sdk['root'] / 'Include'}", f"/I{sdk['root'] / 'Include/glslang/Include'}", f"/I{include}"],
        link_flags=[sdk["loader_lib"], *libraries],
    )
    run = run_logged([binary], args.work / "run.log", env=environment(env, sdk), timeout=90)
    metrics = values(run.stdout)
    samples = [[float(number) for number in line[7:].split(",")]
               for line in run.stdout.splitlines() if line.startswith("sample=")]
    if (metrics.get("result") != "pass" or metrics.get("operation") != "forward-c2c-fp32"
            or metrics.get("validation_errors") != "0" or len(samples) != 64
            or int(metrics.get("timestamp_valid_bits", 0)) <= 0 or float(metrics.get("gpu_ns", 0)) <= 0):
        raise SetupError("VkFFT did not report all checked samples, Vulkan timestamps, and validation status.")
    metrics.pop("sample")
    write_json(args.work / "vkfft.json", {
        "version": VERSION, "archive_sha256": digest, "sdk": sdk["version"],
        "configuration": selected, "os": list(sys.getwindowsversion()[:3]),
        "compiled": True, "native_execution": "passed", "result": metrics,
        "buffer": {"layout": "complex-interleaved-fp32", "direction": "forward",
                   "size_bytes": 64 * 2 * 4, "in_place": True, "batches": 1},
        "sample_fields": ["index", "input_real", "input_imag", "gpu_real", "gpu_imag", "cpu_real", "cpu_imag"],
        "samples": samples,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--vulkan-sdk", type=Path)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.archive = args.archive.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        verify(args, windows)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-vkfft: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
