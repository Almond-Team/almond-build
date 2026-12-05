"""Compile and run native probes with the selected Windows toolchain."""

import os
from pathlib import Path

from verify_windows import native_commands

from almond_build.integrations.conan_graph import packages, run_logged


def visual_studio_environment(windows, selected):
    compiler, linker, env = native_commands(windows, selected)
    env["INCLUDE"] = os.pathsep.join(str(item)[2:] for item in compiler if str(item).startswith("/I"))
    env["LIB"] = os.pathsep.join(str(item)[9:] for item in linker if str(item).startswith("/LIBPATH:"))
    sdk = Path(windows["sdk"]["root"]) / "bin" / selected["sdk_version"] / "x64"
    msvc = Path(windows["msvc"]["path"]).parent
    env["PATH"] = os.pathsep.join([str(msvc), str(sdk), env["PATH"]])
    return env


def graph_flags(graph, components=None):
    compile_flags = []
    link_flags = []
    runtimes = []
    for package in packages(graph):
        if package["context"] != "host":
            continue
        infos = package["cpp_info"]
        allowed = components.get(package["name"]) if components else None
        for name, info in infos.items():
            if allowed and name not in allowed:
                continue
            compile_flags.extend(f"/I{path}" for path in info.get("includedirs") or ())
            compile_flags.extend(f"/D{macro}" for macro in info.get("defines") or ())
            link_flags.extend(f"/LIBPATH:{path}" for path in info.get("libdirs") or ())
            link_flags.extend(lib + ".lib" for lib in (info.get("libs") or []) + (info.get("system_libs") or []))
            runtimes.extend(info.get("bindirs") or ())
    return tuple(list(dict.fromkeys(sequence)) for sequence in (compile_flags, link_flags, runtimes))


def native_program(windows, selected, sources, work, *, cc_flags=(), link_flags=(), runtime=()):
    work.mkdir(parents=True, exist_ok=False)
    compiler, linker, env = native_commands(windows, selected)
    objects = []
    for path in sources:
        obj = work / f"{path.stem}.obj"
        run_logged([*compiler, "/EHsc", *cc_flags, f"/Fo{obj}", path], work / f"{path.stem}.compile.log",
                   cwd=work, env=env)
        objects.append(obj)
    exe = work / "probe.exe"
    commands = [*linker, f"/OUT:{exe}", f"/PDB:{exe.with_suffix('.pdb')}", *objects, *link_flags, "kernel32.lib"]
    run_logged(commands, work / "link.log", cwd=work, env=env)
    dirs = [str(path) for path in runtime if Path(path).is_dir()]
    env["PATH"] = os.pathsep.join([*dirs, env["PATH"]])
    return exe, env
