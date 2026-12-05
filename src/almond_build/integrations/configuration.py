
"""Describe a selected Windows configuration and its separate Conan profiles."""

import hashlib
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .instrumentation import DIAGNOSTIC_MODES, UNSUPPORTED, instrumentation
from .windows import SetupError, discover_windows

MODES = {
    "debug": ("Debug", ("/Od", "/Z7"), ("/DEBUG:FULL", "/INCREMENTAL:NO")),
    "release-debug-info": (
        "RelWithDebInfo", ("/O2", "/Z7", "/DNDEBUG"),
        ("/DEBUG:FULL", "/OPT:REF", "/OPT:ICF", "/INCREMENTAL:NO"),
    ),
    "release": ("Release", ("/O2", "/DNDEBUG"), ("/OPT:REF", "/OPT:ICF", "/INCREMENTAL:NO")),
}
MODES["profile"] = MODES["release-debug-info"]


def add_configuration_arguments(parser):
    parser.add_argument("--compiler", choices=("msvc", "clang-cl"), default="msvc")
    parser.add_argument("--cppstd", type=int, choices=(20, 23), default=20)
    parser.add_argument("--mode", choices=(*MODES, *DIAGNOSTIC_MODES, *UNSUPPORTED), default="debug")
    parser.add_argument("--runtime", choices=("dynamic", "static"),
                        help="Default: dynamic except standalone UBSan, which needs the static release CRT")
    parser.add_argument("--instrument-package", action="append", default=[], metavar="NAME",
                        help="Also instrument this Conan host package using a compatible recipe")
    parser.add_argument("--write-profiles", action="store_true", help="Write separate Conan host/build profiles")
    parser.add_argument("--profile-dir", type=Path, help="Parent directory for the keyed profile folder")


def discover_profile_environment(args, manifest):
    for name in ("msvc_toolset", "sdk_version"):
        found = getattr(args, name)
        expected = manifest.get(name)
        if not expected:
            raise SetupError(f"Tool manifest must specify {name}.")
        if found and found != expected:
            raise SetupError(f"Profile expects {name} {expected}; requested {found}.")
        setattr(args, name, expected)
    windows = discover_windows(args)
    if windows["clang_cl"]["version"] != manifest.get("clang_version"):
        raise SetupError(
            f"Profile expects clang-cl {manifest.get('clang_version')}; "
            f"found {windows['clang_cl']['version']} at {windows['clang_cl']['path']}."
        )
    return windows


def configuration(windows, compiler, cppstd, mode, runtime, instrument_packages=()):
    msvc = windows["msvc"]
    driver = msvc if compiler == "msvc" else windows["clang_cl"]
    runtime = runtime or ("static" if mode == "ubsan" else "dynamic")
    diagnostic = instrumentation(windows, compiler, mode, runtime)
    package_names = sorted(set(instrument_packages))
    if any(not re.fullmatch(r"[a-z0-9_][a-z0-9_+.-]*", name) for name in package_names):
        raise SetupError("--instrument-package requires a Conan package name without a version or a pattern.")
    if package_names and diagnostic is None:
        raise SetupError("--instrument-package requires a sanitizer or coverage mode.")
    base_mode = ("debug" if compiler == "msvc" else "release-debug-info") if diagnostic else mode
    build_type, compile_flags, link_flags = MODES[base_mode]
    runtime_type = "Debug" if build_type == "Debug" else "Release"
    crt = "MD" if runtime == "dynamic" else "MT"
    if runtime_type == "Debug":
        crt += "d"
    language_flag = f"/std:c++{cppstd}" if compiler == "msvc" else f"/clang:-std=c++{cppstd}"
    identity = {
        "os": "Windows", "arch": "x86_64", "compiler": compiler,
        "compiler_version": driver["version"], "compiler_build": driver.get("build", driver["version"]),
        "msvc_toolset": msvc["toolset"], "linker_version": msvc["linker_version"],
        "stl_version": msvc["stl"]["version"], "stl_update": msvc["stl"]["update"],
        "sdk_version": windows["sdk"]["version"], "cppstd": cppstd, "mode": mode,
        "build_type": build_type, "runtime": runtime, "runtime_type": runtime_type, "crt": crt,
    }
    if diagnostic:
        identity["instrumentation"] = mode
        identity["instrument_packages"] = package_names
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    key = f"{compiler}-cxx{cppstd}-{mode}-{crt.lower()}-{hashlib.sha256(encoded).hexdigest()[:16]}"
    selected = {
        **identity, "key": key, "compiler_path": driver["path"], "linker_path": msvc["linker"],
        "compile_flags": [language_flag, f"/{crt}", *compile_flags], "link_flags": list(link_flags),
    }
    if diagnostic:
        selected["diagnostic"] = diagnostic
        selected["compile_flags"].extend(diagnostic["compile_flags"])
        selected["link_flags"] = list(dict.fromkeys([*link_flags, *diagnostic["link_flags"]]))
    return selected


def conan_profile(selected, windows):
    msvc = windows["msvc"]
    compiler_minor = msvc["version"].split(".")[1]
    if selected["compiler"] == "msvc":
        compiler_settings = {
            "compiler": "msvc", "compiler.version": f"19{compiler_minor[0]}",
            "compiler.update": int(compiler_minor[1:]),
        }
    else:
        compiler_settings = {
            "compiler": "clang", "compiler.version": selected["compiler_version"].split(".")[0],
            "compiler.runtime_version": f"v14{compiler_minor[0]}",
        }
    settings = {
        "os": selected["os"], "arch": selected["arch"], "build_type": selected["build_type"],
        **compiler_settings, "compiler.cppstd": selected["cppstd"],
        "compiler.runtime": selected["runtime"], "compiler.runtime_type": selected["runtime_type"],
    }

    def portable(path):
        return Path(path).as_posix()

    executable_paths = {"c": portable(selected["compiler_path"]), "cpp": portable(selected["compiler_path"])}
    conf = {
        "tools.build:compiler_executables": json.dumps(executable_paths),
        "tools.microsoft.msbuild:installation_path": portable(msvc["installation"]),
        "tools.microsoft:winsdk_version": selected["sdk_version"],
        "user.almond:msvc_toolset": selected["msvc_toolset"],
        "user.almond:compiler_build": selected["compiler_build"],
        "user.almond:stl_update": selected["stl_update"],
        "tools.info.package_id:confs": json.dumps([
            "tools.microsoft:winsdk_version", "user.almond:msvc_toolset",
            "user.almond:compiler_build", "user.almond:stl_update",
        ]),
    }
    scoped = []
    if diagnostic := selected.get("diagnostic"):
        conf["user.almond:requested_instrumentation"] = selected["instrumentation"]
        for scope in ("&", *(f"{name}/*" for name in selected["instrument_packages"])):
            flags = {
                "user.almond:instrumentation": selected["instrumentation"],
                "user.almond:diagnostic_runtime_dirs": json.dumps(diagnostic["runtime_dirs"]),
                "tools.build:cflags": json.dumps(diagnostic["compile_flags"]),
                "tools.build:cxxflags": json.dumps(diagnostic["compile_flags"]),
                "tools.build:exelinkflags": json.dumps(diagnostic["link_flags"]),
                "tools.build:sharedlinkflags": json.dumps(diagnostic["link_flags"]),
                "tools.info.package_id:confs": json.dumps([
                    *json.loads(conf["tools.info.package_id:confs"]), "user.almond:instrumentation",
                ]),
            }
            scoped.extend(f"{scope}:{name}={value}" for name, value in flags.items())
    options = []
    if managed := selected.get("managed"):
        package = managed["package"] + "/*"
        scoped.extend(f"{package}:user.almond:{key}={managed[key]}" for key in ("profile", "backend"))
        options = [f"{package}:{key}={value}" for key, value in sorted(managed["options"].items())]
    return "\n".join([
        "[settings]", *(f"{name}={value}" for name, value in settings.items()),
        "", "[conf]", *(f"{name}={value}" for name, value in conf.items()), *scoped, "",
        *(["[options]", *options, ""] if options else []),
    ])


def write_text(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False,
    ) as file:
        staged = Path(file.name)
        try:
            file.write(content)
            file.close()
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


@contextmanager
def workspace_write_lock(directory, message="Another process is changing the project configuration.", *, timeout=0):
    directory.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with (directory / "write.lock").open("a+b") as lock:
        lock.seek(0)
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise SetupError(message) from error
                time.sleep(0.1)
        yield


def write_profiles(directory, host, windows):
    build = configuration(windows, "msvc", 20, "release", "dynamic")
    directory = directory.resolve() / host["key"]
    host_path = directory / "host.profile"
    build_path = directory / "build.profile"
    selection_path = directory / "selection.json"
    write_text(host_path, conan_profile(host, windows))
    write_text(build_path, conan_profile(build, windows))
    write_text(selection_path, json.dumps(host, indent=2) + "\n")
    return {"host": str(host_path), "build": str(build_path), "directory": str(directory),
            "selection": str(selection_path)}
