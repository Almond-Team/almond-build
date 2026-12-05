"""Probe local Windows compiler cache behavior without enabling it for project builds."""

import argparse
import json
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from verify_compiler_tools import FIXTURE
from verify_windows import native_commands, verify_pdb

from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.tools import add_tool_arguments, artifact_sha256, prepare_tools, read_manifest, tool_overrides
from almond_build.integrations.windows import SetupError, add_windows_arguments


def cache_environment(name, work, env):
    env = {key: value for key, value in env.items() if not key.upper().startswith(name.upper() + "_")}
    config = work / "cache.conf"
    config.touch()
    if name == "ccache":
        return env | {"CCACHE_DIR": str(work / "cache"), "CCACHE_CONFIGPATH": str(config),
                      "CCACHE_COMPILERCHECK": "content", "CCACHE_LOGFILE": str(work / "ccache.log")}
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    return env | {"SCCACHE_DIR": str(work / "cache"), "SCCACHE_CONF": str(config), "SCCACHE_SERVER_PORT": str(port),
                  "SCCACHE_IDLE_TIMEOUT": "60"}


def statistics(name, tool, log, env):
    flags = ["--show-stats", "--stats-format=json"] if name == "sccache" else ["--print-stats"]
    stdout = run_logged([tool, *flags], log, env=env, timeout=30).stdout
    if name == "sccache":
        stats = json.loads(stdout)["stats"]
        return (sum(stats["cache_hits"]["counts"].values()), sum(stats["cache_misses"]["counts"].values()))
    stats = {key: int(count) for key, count in (line.split() for line in stdout.splitlines() if line.strip())}
    return stats["direct_cache_hit"] + stats["preprocessed_cache_hit"], stats["cache_miss"]


def build(compiler, linker, env, work, *, prefix, phase, name, llvm, expected, modules):
    source = work / ("cache_probe.cppm" if modules else "compile_probe.cpp")
    obj = work / "probe.obj"
    exe = work / "probe.exe"
    pdb = exe.with_suffix(".pdb")
    bmi = work / ("probe.ifc" if name == "msvc" else "probe.pcm")
    importer = work / "importer.obj"
    for path in (obj, exe, pdb, bmi, importer):
        path.unlink(missing_ok=True)
    if modules:
        interface_flags, import_flags = (
            (["/interface", "/TP", "/ifcOutput", bmi], ["/reference", f"almond.compile_cache={bmi}"])
            if name == "msvc" else
            (["-x", "c++-module", f"-fmodule-output={bmi}"], [f"-fmodule-file=almond.compile_cache={bmi}"])
        )
    else:
        interface_flags = []
    compile_log = work / f"{phase}-compile.log"
    run_logged([*prefix, *compiler, "/EHsc", *interface_flags, f"/Fo{obj}", source], compile_log,
               cwd=work, env=env, timeout=60)
    module_outputs = [bmi] if modules else []
    if not all(path.is_file() and path.stat().st_size for path in (obj, *module_outputs)):
        raise SetupError(f"{phase}: compilation omitted an object or module interface. See {compile_log}.")
    objects = [obj]
    if modules:
        run_logged([*prefix, *compiler, "/EHsc", *import_flags, f"/Fo{importer}", FIXTURE / "cache_import.cpp"],
                   work / f"{phase}-import.log", cwd=work, env=env, timeout=60)
        objects.append(importer)
    run_logged([*linker, f"/OUT:{exe}", f"/PDB:{pdb}", *objects, "kernel32.lib"],
               work / f"{phase}-link.log", cwd=work, env=env, timeout=60)
    actual = run_logged([exe], work / f"{phase}-run.log", cwd=work, env=env, timeout=30).stdout.strip()
    target = "cache_probe" if modules else "compile_probe"
    if actual != f"{target}={expected}":
        raise SetupError(f"{phase}: expected {expected} from {target}. Observed {actual!r}.")
    return {"run": actual, "outputs": {path.name: artifact_sha256(path) for path in [*objects, *module_outputs]},
            "pdb": verify_pdb(exe, pdb, llvm, work, env)}


def verify_sequence(cache, tool, windows, compiler_name, env, work, *, modules):
    work.mkdir()
    selected = configuration(windows, compiler_name, 20, "debug", None)
    compiler, linker, _ = native_commands(windows, selected)
    compiler = ["/std:c++20" if flag == "/clang:-std=c++20" else flag for flag in compiler]
    llvm = Path(windows["clang_cl"]["path"]).parent
    source = work / ("cache_probe.cppm" if modules else "compile_probe.cpp")
    shutil.copyfile(FIXTURE / source.name, source)
    original = source.read_text(encoding="utf-8")
    old, new = ("return 41;", "return 43;") if modules else ("Chain<37>", "Chain<39>")
    initial, changed = (41, 43) if modules else (42, 44)
    receipt = {"configuration": selected, "phases": {}}
    for phase in ("cold", "warm", "changed"):
        if phase == "changed":
            source.write_text(original.replace(old, new), encoding="utf-8")
        before = statistics(cache, tool, work / f"{phase}-before.log", env)
        expected = changed if phase == "changed" else initial
        outcome = build(compiler, linker, env, work, prefix=[tool], phase=phase, name=compiler_name,
                        llvm=llvm, expected=expected, modules=modules)
        hits, misses = statistics(cache, tool, work / f"{phase}-after.log", env)
        receipt["phases"][phase] = outcome | {"hits": hits - before[0], "misses": misses - before[1]}
    return receipt


def verify_modules(cache, tool, windows, compiler_name, env, work):
    try:
        result = verify_sequence(cache, tool, windows, compiler_name, env, work, modules=True)
    except SetupError as error:
        result = {"observed_failure": str(error)}
    else:
        phases = result["phases"]
        if ([(row["hits"], row["misses"]) for row in phases.values()] == [(0, 2), (2, 0), (0, 2)]
                and phases["cold"]["outputs"] == phases["warm"]["outputs"]):
            return result | {"qualified": True}

    selected = configuration(windows, compiler_name, 20, "debug", None)
    compiler, linker, _ = native_commands(windows, selected)
    source = work / "cache_probe.cppm"
    shutil.copyfile(FIXTURE / source.name, source)
    llvm = Path(windows["clang_cl"]["path"]).parent
    result["uncached_control"] = build(
        compiler, linker, env, work, prefix=[], phase="uncached-control", name=compiler_name,
        llvm=llvm, expected=41, modules=True,
    )
    return result | {"qualified": False}


def qualify(name, tool, windows, work):
    path = tool["path"]
    _, _, env = native_commands(windows, configuration(windows, "clang-cl", 20, "debug", None))
    env = cache_environment(name, work, env)
    if name == "sccache":
        run_logged([path, "--start-server"], work / "start.log", env=env, timeout=30)
    try:
        plain = verify_sequence(name, path, windows, "clang-cl", env, work / "plain", modules=False)
        if [(row["hits"], row["misses"]) for row in plain["phases"].values()] != [(0, 1), (1, 0), (0, 1)]:
            raise SetupError(f"{name} did not cache and invalidate the ordinary compile action.")
        if plain["phases"]["cold"]["outputs"]["probe.obj"] != plain["phases"]["warm"]["outputs"]["probe.obj"]:
            raise SetupError(f"{name} restored a different ordinary object.")
        modules = {"clang-cl": verify_modules(name, path, windows, "clang-cl", env, work / "clang-modules")}
        if name == "sccache":
            modules["msvc"] = verify_modules(name, path, windows, "msvc", env, work / "msvc-modules")
    finally:
        if name == "sccache":
            run_logged([path, "--stop-server"], work / "stop.log", env=env, timeout=30)
    write_json(work / "cache.json", {"plain": plain, "named_modules": modules, "tool": tool})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    add_tool_arguments(parser)
    parser.add_argument("cache", choices=("sccache", "ccache"))
    parser.add_argument("--prepare", action="store_true", help="Allow preparing the pinned binary")
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    try:
        manifest = read_manifest(args.manifest)
        entries = {args.cache: manifest["optional_tools"][args.cache]}
        tool = prepare_tools(entries, args.cache_dir, tool_overrides(args.tool, entries), offline=not args.prepare)
        selected = tool[args.cache]
        if not selected["path"]:
            raise SetupError("\n".join(selected["diagnostics"]))
        windows = discover_profile_environment(args, manifest)
        work = args.work.resolve()
        work.mkdir(parents=True)
        qualify(args.cache, selected, windows, work)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-compile-cache: {error}", file=sys.stderr)
        return 1
    print(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
