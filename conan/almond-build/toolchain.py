"""Map an explicit Windows Conan profile to Xmake switches."""

import hashlib
import json
from pathlib import Path

from conan.errors import ConanException
from conan.tools.env.environment import create_env_script
from conan.tools.files import save

MODE = {"Debug": "debug", "RelWithDebInfo": "releasedbg", "Release": "release"}


def xmake_build_subdir(settings):
    # MSVC's module scanner appends target names and hashes to this path.
    return Path("x") / settings["key"].rsplit("-", 1)[-1]


def configuration(recipe):
    settings = recipe.settings
    conf = recipe.conf
    build_type = str(settings.build_type)
    compiler = str(settings.compiler)
    runtime = settings.get_safe("compiler.runtime")
    runtime_type = settings.get_safe("compiler.runtime_type")
    std = settings.get_safe("compiler.cppstd")
    if (
        str(settings.os) != "Windows" or str(settings.arch) != "x86_64"
        or compiler not in {"msvc", "clang"} or build_type not in MODE
        or std not in {"20", "23"} or runtime not in {"dynamic", "static"}
        or runtime_type not in {"Debug", "Release"}
    ):
        raise ConanException(f"Unsupported Almond Xmake host settings: {settings.dumps()}")
    executable = conf.get("tools.build:compiler_executables", default={}, check_type=dict).get("cpp")
    toolset = conf.get("user.almond:msvc_toolset")
    sdk = conf.get("tools.microsoft:winsdk_version")
    installation = conf.get("tools.microsoft.msbuild:installation_path")
    vc = Path(installation or ".") / "VC"
    msvc_bin = vc / "Tools/MSVC" / (toolset or "") / "bin/Hostx64/x64"
    vcvars = vc / "Auxiliary/Build/vcvarsall.bat"
    if not executable or not sdk or not toolset or not vcvars.is_file() or not (msvc_bin / "link.exe").is_file():
        raise ConanException("Prepare an explicit host profile with scripts/doctor.py --write-profiles.")
    expected_driver = "cl.exe" if compiler == "msvc" else "clang-cl.exe"
    driver = Path(executable).resolve()
    if driver.name.lower() != expected_driver or not driver.is_file():
        raise ConanException(f"Expected {expected_driver} for {compiler}, found {driver}.")
    if compiler == "msvc" and driver != (msvc_bin / "cl.exe").resolve():
        raise ConanException(f"Conan MSVC driver {driver} does not match toolset {toolset}.")
    crt = "MD" if runtime == "dynamic" else "MT"
    if runtime_type == "Debug":
        crt += "d"
    result = {
        "arch": "x64", "platform": "windows", "toolchain": "msvc" if compiler == "msvc" else "clang-cl",
        "mode": MODE[build_type], "crt": crt, "language": f"c++{std}",
        "driver": driver.as_posix(), "linker": (msvc_bin / "link.exe").as_posix(),
        "toolset": toolset, "sdk": sdk, "vcvars": str(vcvars),
        "compiler_build": conf.get("user.almond:compiler_build"),
        "stl_update": conf.get("user.almond:stl_update"),
    }
    if mode := conf.get("user.almond:instrumentation"):
        if mode != conf.get("user.almond:requested_instrumentation"):
            raise ConanException("Inconsistent host instrumentation. Regenerate the Almond profiles.")
        flags = {
            name: conf.get(f"tools.build:{name}", default=[], check_type=list)
            for name in ("cflags", "cxxflags", "exelinkflags", "sharedlinkflags")
        }
        if not all(flags.values()):
            raise ConanException(f"Missing compiler or linker flags in the host profile for {mode}.")
        result.update(instrumentation=mode, diagnostic_flags=flags, runtime_dirs=conf.get(
            "user.almond:diagnostic_runtime_dirs", default=[], check_type=list,
        ))
    digest = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()[:16]
    mode = result.get("instrumentation", MODE[build_type])
    return {**result, "key": f"{result['toolchain']}-cxx{std}-{mode}-{crt.lower()}-{digest}"}


class XmakeToolchain:
    def __init__(self, recipe):
        self.recipe = recipe

    def generate(self):
        data = configuration(self.recipe)
        data["builddir"] = (Path(self.recipe.build_folder) / xmake_build_subdir(data)).as_posix()
        save(self.recipe, "almond-toolchain.json", json.dumps(data, indent=2) + "\n")
        save(self.recipe, "almond-conan.lua", Path(__file__).with_name("almond-conan.lua").read_text())
        create_env_script(
            self.recipe, '@echo off\nset "VSCMD_SKIP_SENDTELEMETRY=1"\n'
            f'call "{data["vcvars"]}" x64 {data["sdk"]} -vcvars_ver={data["toolset"]}\n',
            "almond-vcvars.bat", "build",
        )
