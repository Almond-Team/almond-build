"""Compile and validate Vulkan SPIR-V on the build machine."""

import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .conan_graph import read_json, run_logged, write_json
from .tools import DEFAULT_CACHE, artifact_sha256, cached_tool, find_tool, read_manifest, verified_cache
from .windows import SetupError


TARGET_ENV = "vulkan1.2"


@dataclass(frozen=True)
class ShaderTools:
    language: str
    compiler: Path
    validator: Path


def external_tool(name, override=None, directories=()):
    if override is not None:
        candidate = override.resolve()
        if candidate.is_file():
            return candidate
        raise SetupError(f"{name} was not found at {candidate}. Select the installed executable.")
    for directory in directories:
        candidate = directory / name
        if candidate.is_file():
            return candidate.resolve()
    found = shutil.which(name)
    if found:
        return Path(found).resolve()
    raise SetupError(f"{name} is unavailable. Select an installed executable explicitly or add it to PATH.")


def add_shader_arguments(parser):
    parser.add_argument("--vulkan-sdk", type=Path, help="Use tools from this Vulkan SDK installation")
    compiler = parser.add_mutually_exclusive_group()
    compiler.add_argument("--slangc", type=Path, help="Path to the Slang shader compiler")
    compiler.add_argument("--dxc", type=Path, help="Path to the DirectX Shader Compiler")
    parser.add_argument("--spirv-val", type=Path, help="Path to the SPIR-V validator")
    parser.add_argument("--shader-cache-dir", type=Path, default=DEFAULT_CACHE,
                        help="Directory for cached shader tools")


def slang_entry(manifest):
    try:
        return read_manifest(manifest)["optional_tools"]["slangc"]
    except KeyError as error:
        raise SetupError(f"No Slang release is pinned in {manifest}.") from error


def shader_tools(args, source, *, project=None):
    language = source.suffix.lower().removeprefix(".")
    root = args.vulkan_sdk or os.environ.get("VULKAN_SDK")
    directories = [Path(root).resolve() / "Bin"] if root else []
    if language == "slang":
        if args.dxc:
            raise SetupError("A .slang source requires slangc. Use --slangc to select it.")
        if args.slangc:
            compiler = external_tool("slangc.exe", args.slangc)
        elif project and project.tools.select("tools.slangc.path") is not None:
            compiler = Path(find_tool(project, "slangc", {"slangc": slang_entry(args.manifest)}))
        else:
            entry = read_manifest(args.manifest).get("optional_tools", {}).get("slangc")
            candidate = cached_tool(args.shader_cache_dir, "slangc", entry) if entry else None
            if candidate and verified_cache(candidate, entry):
                compiler = candidate
            else:
                try:
                    compiler = external_tool("slangc.exe", directories=directories)
                except SetupError as error:
                    raise SetupError(f"{error} Prepare the pinned compiler with scripts/shaders.py prepare.") from error
    elif language == "hlsl":
        if args.slangc:
            raise SetupError("The HLSL compatibility path uses DXC. Use --dxc to select it.")
        compiler = external_tool("dxc.exe", args.dxc, directories)
    else:
        raise SetupError(f"Expected a .slang or .hlsl shader, got {source}.")
    return ShaderTools(language, compiler, external_tool("spirv-val.exe", args.spirv_val, directories))


def slang_dependencies(depfile, directory):
    text = depfile.read_text(encoding="utf-8").replace("\\\n", " ")
    _, separator, prerequisites = text.partition(": ")
    if not separator or not prerequisites.strip():
        raise SetupError(f"Slang dependency output is incomplete: {depfile}.")
    tokens = re.findall(r"(?:\\.|[^\s\\])+", prerequisites)
    paths = [re.sub(r"\\(.)", r"\1", token).replace("$$", "$") for token in tokens]
    return {(directory / path).resolve() for path in paths}


def dependency_hashes(paths):
    return {str(path): artifact_sha256(path) for path in sorted(paths)}


def compile_spirv(source, output, tools, *, entry="main", stage=None):
    source, output = source.resolve(), output.resolve()
    if output.suffix.lower() != ".spv":
        raise SetupError(f"Expected a .spv output, got {output}.")

    if tools.language == "slang":
        flags = ["-entry", entry, "-target", "spirv", "-profile", "spirv_1_5", "-emit-spirv-directly"]
        if stage:
            flags.extend(("-stage", stage))
        compiler_name = "slangc"
        companions = ("slang-compiler.dll", "slang.dll", "slang-glslang.dll", "slang-glsl-module.dll")
    else:
        if stage not in (None, "compute"):
            raise SetupError("The DXC compatibility path supports compute shaders.")
        flags = ["-spirv", f"-fspv-target-env={TARGET_ENV}", "-E", entry, "-T", "cs_6_0"]
        compiler_name, companions = "dxc", ("dxcompiler.dll", "dxil.dll")

    state = output.with_suffix(".json")
    key = {
        "source": str(source),
        "arguments": flags,
        "target_environment": TARGET_ENV,
        "tools": {name: {"path": str(path), "sha256": artifact_sha256(path)}
                  for name, path in ((compiler_name, tools.compiler), ("spirv-val", tools.validator))},
        "compiler_dlls": dependency_hashes(
            tools.compiler.with_name(name) for name in companions if tools.compiler.with_name(name).is_file()
        ),
    }
    if output.is_file() and state.is_file():
        try:
            previous = read_json(state)
            if (previous["input"] == key and str(source) in previous["dependencies"]
                    and previous["dependencies"] == dependency_hashes(map(Path, previous["dependencies"]))
                    and previous["spirv_sha256"] == artifact_sha256(output)):
                return {**previous, "rebuilt": False}
        except (OSError, KeyError, TypeError, ValueError):
            pass

    compiler_log = output.with_suffix(f".{compiler_name}.log")
    validation_log = output.with_suffix(".spirv-val.log")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="spirv-", dir=output.parent) as stage_dir:
        pending = Path(stage_dir) / output.name
        depfile = pending.with_suffix(".d")
        if tools.language == "slang":
            arguments = [source, *flags, "-depfile", depfile, "-o", pending]
        else:
            arguments = [*flags, "-Fo", pending, source]
        run_logged([tools.compiler, *arguments], compiler_log, cwd=source.parent, timeout=60)
        run_logged([tools.validator, "--target-env", TARGET_ENV, pending], validation_log, timeout=60)
        dependencies = {source}
        if tools.language == "slang":
            dependencies.update(slang_dependencies(depfile, source.parent))
        result = {
            "input": key,
            "dependencies": dependency_hashes(dependencies),
            "spirv_sha256": artifact_sha256(pending),
            "compile_log": str(compiler_log),
            "validation_log": str(validation_log),
        }
        write_json(pending.with_suffix(".json"), result)
        pending.replace(output)
        pending.with_suffix(".json").replace(state)
    return {**result, "rebuilt": True}
