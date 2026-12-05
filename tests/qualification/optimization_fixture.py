"""Build and measure the native Windows COFF optimization fixture."""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from time import perf_counter

from verify_windows import ROOT, native_commands, verify_pdb

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.configuration import configuration
from almond_build.integrations.tools import artifact_sha256
from almond_build.integrations.windows import SetupError


SOURCE = ROOT / "examples/qualification/optimization"
DISTRIBUTIONS = ("typical", "mixed")
OPTIMIZATIONS = {"msvc": ("baseline", "lto-full"), "clang-cl": ("baseline", "lto-full", "lto-thin")}
TRAINING_ROUNDS = 160
REPLAY_ROUNDS = 320
REPLAY_SAMPLES = 7


def identity(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def fingerprint(path):
    return {"path": str(path), "sha256": artifact_sha256(path)}


def timed_command(command, directory, log, env):
    start = perf_counter()
    run_logged(command, directory / log, cwd=directory, env=env)
    return {
        "command": [str(argument) for argument in command],
        "seconds": perf_counter() - start,
    }


def require_ltcg_toolset(archive, producer, consumer):
    if producer != consumer:
        raise SetupError(f"LTCG archive {archive} was built with MSVC {producer}. "
                         f"Rebuild it with the selected MSVC {consumer}.")


class Fixture:
    def __init__(self, windows, compiler, cppstd, root):
        self.compiler = compiler
        self.windows = windows
        self.root = root
        self.selected = configuration(windows, compiler, cppstd, "profile", None)
        self.cc, self.link, self.env = native_commands(windows, self.selected)
        self.llvm = Path(windows["clang_cl"]["path"]).parent
        self.msvc = Path(windows["msvc"]["path"]).parent
        self.archiver = self.msvc / "lib.exe" if compiler == "msvc" else self.llvm / "llvm-lib.exe"
        self.cc.append("/EHsc")
        for variable in ("LLVM_PROFILE_FILE", "VCPROFILE_PATH", "VCPROFILE_ALLOC_SCALE"):
            self.env.pop(variable, None)
        if compiler == "msvc":
            self.env["PATH"] = os.pathsep.join([str(self.msvc), self.env.get("PATH", "")])
        else:
            self.link[0] = self.llvm / "lld-link.exe"
        self.inputs = {
            "configuration": self.selected,
            "tools": {name: fingerprint(Path(path)) for name, path in
                      (("compiler", self.cc[0]), ("linker", self.link[0]), ("archiver", self.archiver))},
            "sources": {name: artifact_sha256(SOURCE / name)
                        for name in ("kernel.cpp", "main.cpp", "workload.hpp")},
        }

    def build(self, label, optimization, *, compile_flags=(), link_flags=(), profile_hash=None,
              executable_name="workload"):
        if optimization not in OPTIMIZATIONS[self.compiler]:
            raise SetupError(f"{optimization} is not qualified for {self.compiler}.")
        settings = {
            **self.inputs, "optimization": optimization, "compile_flags": list(compile_flags),
            "link_flags": list(link_flags), "profile_sha256": profile_hash, "executable_name": executable_name,
        }
        key = identity(settings)[:16]
        directory = self.root / f"{label}-{key}"
        directory.mkdir(parents=True, exist_ok=False)
        compiler = [*self.cc, *compile_flags]
        linker = [*self.link, *link_flags]
        cache = directory / "lto-cache"
        if optimization != "baseline":
            if self.compiler == "msvc":
                compiler.append("/GL")
                linker.append("/LTCG")
            elif optimization == "lto-thin":
                compiler.append("/clang:-flto=thin")
                linker.append(f"/lldltocache:{cache}")
            else:
                compiler.append("/clang:-flto=full")

        obj = directory / "kernel.obj"
        archive = directory / "kernel.lib"
        main = directory / "main.obj"
        steps = [
            timed_command([*compiler, f"/Fo{obj}", SOURCE / "kernel.cpp"], directory, "kernel.log", self.env),
            timed_command([self.archiver, "/NOLOGO", f"/OUT:{archive}", obj], directory, "lib.log", self.env),
            timed_command([*compiler, f"/Fo{main}", SOURCE / "main.cpp"], directory, "main.log", self.env),
        ]
        exe = directory / f"{executable_name}.exe"
        pdb = exe.with_suffix(".pdb")
        steps.append(timed_command(
            [*linker, f"/OUT:{exe}", f"/PDB:{pdb}", main, archive, "kernel32.lib"],
            directory, "link.log", self.env,
        ))
        if optimization == "lto-thin" and not any(cache.glob("llvmcache-*")):
            raise SetupError(f"No ThinLTO cache entries in {cache}.")
        debug = verify_pdb(exe, pdb, self.llvm, directory, self.env)
        dump = run_logged([self.llvm / "llvm-readobj.exe", "--sections", exe], directory / "sections.log",
                          cwd=directory, env=self.env).stdout
        sections = {
            name: {"virtual_bytes": int(virtual, 0), "raw_bytes": int(raw, 0)}
            for name, virtual, raw in re.findall(
                r"Name: (\.[^\s]+)[^\n]*\n\s*VirtualSize: (\w+)\s+VirtualAddress: \w+\s+RawDataSize: (\w+)",
                dump,
            )
        }
        if ".text" not in sections:
            raise SetupError(f"No PE .text section size found for {exe}.")
        result = {
            "key": key, "settings": settings, "steps": steps,
            "build_seconds": sum(step["seconds"] for step in steps),
            "sections": sections, "exe_bytes": exe.stat().st_size,
            "exe": fingerprint(exe), "pdb": {**debug, **fingerprint(pdb)},
            "archive": fingerprint(archive), "thinlto_cache": str(cache) if cache.is_dir() else None,
        }
        write_json(directory / "build.json", result)
        return result

    def run(self, build, distribution, rounds, log, env=None):
        directory = Path(build["exe"]["path"]).parent
        result = run_logged([build["exe"]["path"], distribution, rounds], directory / log,
                            cwd=directory, env=self.env if env is None else env, timeout=120)
        match = re.fullmatch(r"workload=(\w+) rounds=(\d+) checksum=(\d+) seconds=([\d.]+)",
                             result.stdout.strip())
        if not match or (match[1], int(match[2])) != (distribution, rounds) or float(match[4]) <= 0:
            raise SetupError(f"Incorrect workload result in {directory / log}.")
        return {"distribution": distribution, "rounds": rounds, "checksum": int(match[3]),
                "seconds": float(match[4])}

    def verify_legacy_archive(self, build, legacy):
        directory = self.root / "legacy-msvc"
        directory.mkdir(exist_ok=False)
        selected = configuration(legacy, "msvc", self.selected["cppstd"], "profile", None)
        compiler, _, _ = native_commands(legacy, selected)
        archive = directory / "kernel.lib"
        obj = directory / "kernel.obj"
        archiver = Path(legacy["msvc"]["path"]).with_name("lib.exe")
        timed_command([*compiler, "/EHsc", "/GL", f"/Fo{obj}", SOURCE / "kernel.cpp"], directory,
                      "legacy-compile.log", self.env)
        timed_command([archiver, "/NOLOGO", f"/OUT:{archive}", obj], directory, "legacy-lib.log", self.env)
        producer = selected["msvc_toolset"]
        consumer = self.selected["msvc_toolset"]
        try:
            require_ltcg_toolset(archive, producer, consumer)
        except SetupError as error:
            action = str(error)
        else:
            raise SetupError("The negative LTCG case needs a different producing toolset.")
        main = Path(build["exe"]["path"]).with_name("main.obj")
        result = run_logged([*self.link, "/LTCG", f"/OUT:{directory / 'rejected.exe'}",
                             main, archive, "kernel32.lib"], directory / "incompatible.log",
                            cwd=directory, env=self.env, check=False)
        if not result.returncode or "C1047" not in result.stdout + result.stderr:
            raise SetupError(f"Did not get C1047 for the incompatible archive. See {directory}.")
        failure = {
            "code": "C1047", "archive": fingerprint(archive), "producer": producer, "consumer": consumer,
            "action": action,
        }
        write_json(directory / "rejection.json", failure)
        return failure
