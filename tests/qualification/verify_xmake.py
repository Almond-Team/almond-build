"""Qualify the independent Conan consumer and clean/incremental Xmake modules."""

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from verify_windows import ROOT, checked, execute

from almond_build.integrations.xmake_config import xmake_environment, xmake_executable

FIXTURES = ROOT / "examples/qualification"


def one(directory, pattern):
    files = list(directory.rglob(pattern))
    if len(files) != 1:
        raise RuntimeError(f"Expected exactly one {pattern} under {directory}, got {len(files)}.")
    return files[0]


def verify(args, directory):
    env = os.environ.copy()
    if args.conan_home:
        env["CONAN_HOME"] = str(args.conan_home.resolve())
    env["XMAKE_GLOBALDIR"] = str(args.work.resolve() / "xmake-global")
    os.environ["XMAKE_GLOBALDIR"] = env["XMAKE_GLOBALDIR"]
    profiles = ["-pr:h", args.host.resolve(), "-pr:b", args.build.resolve(), "--no-remote"]
    conan = shutil.which("conan", path=env["PATH"])
    if not conan:
        raise RuntimeError("Conan is missing.")
    checked([conan, "export", ROOT / "conan/almond-build"], ROOT, env)
    checked([conan, "export", FIXTURES / "private"], ROOT, env)
    checked([conan, "create", FIXTURES / "native", *profiles, "--build=missing"], ROOT, env)
    independent = directory / "consumer"
    checked([conan, "build", FIXTURES / "consumer", *profiles, "-of", independent], ROOT, env)
    checked([one(independent, "almond_qual_consumer.exe")], independent, env)
    metadata = json.loads(one(independent, "almond-deps.json").read_text())
    core = metadata["components"]["almond-qual-native::core"]
    assert core["defines"] == ["ALMOND_CORE_LEVEL=2"], core
    assert [Path(entry).name for entry in core["archives"]] == [
        "almond_qual_core.lib", "almond_qual_private.lib",
    ], core
    assert len(core["includedirs"]) == 1 and Path(core["includedirs"][0]).name == "core", core
    assert {Path(source).name for source in core["modules"]} == {"partition.cppm", "qualification.cppm"}, core

    local = directory / "src"
    shutil.copytree(FIXTURES / "native", local, ignore=shutil.ignore_patterns(".xmake", "__pycache__"))
    output = directory / "local"
    checked([conan, "build", local, *profiles, "-of", output], ROOT, env)
    metadata = one(output, "almond-toolchain.json").parent
    prepared, build_env = xmake_environment(metadata)
    xmake = xmake_executable(build_env)
    separate = "almond_qual_independent"
    importer = "almond_qual_importer"
    checked([xmake, "build", "-y", separate], local, build_env)
    clean = checked([xmake, "build", "-y", "-v", importer], local, build_env)
    assert "compiling.module" in clean and "almond.qualification:partition" in clean, clean
    checked([one(output, importer + ".exe")], local, build_env)

    independent_exe = one(output, separate + ".exe")
    independent_obj = one(output, "independent.cpp.obj")
    importer_obj = one(output, "importer.cpp.obj")
    bmi_ext = "ifc" if prepared["toolchain"] == "msvc" else "pcm"
    artifacts = [path for path in Path(prepared["builddir"]).rglob(f"*.{bmi_ext}")
                 if "almond" in path.name]
    assert artifacts, f"No named module artifacts under {prepared['builddir']}."
    importer_time = importer_obj.stat().st_mtime_ns
    unchanged = [file.stat().st_mtime_ns for file in (independent_exe, independent_obj)]

    part = local / "modules/partition.cppm"
    # Xmake records source modification times with second-level precision on Windows.
    time.sleep(1.1)
    part.write_text(part.read_text().replace("return 0;", "return 1;"), encoding="utf-8")
    incremental = checked([xmake, "build", "-y", "-v", importer], local, build_env)
    assert "almond.qualification:partition" in incremental, incremental
    assert importer_obj.stat().st_mtime_ns > importer_time, incremental
    checked([one(output, importer + ".exe"), "changed"], local, build_env)
    checked([xmake, "build", "-y", separate], local, build_env)
    assert [file.stat().st_mtime_ns for file in (independent_exe, independent_obj)] == unchanged, incremental

    bad_env = {**build_env, "XMAKE_CONFIGDIR": str(directory / "stale")}
    bad = execute([
        xmake, "f", "-y", f"--almond_conan_dir={metadata.as_posix()}",
        "--plat=windows", "--arch=x64", f"--builddir={prepared['builddir']}",
        f"--toolchain={prepared['toolchain']}", f"--mode={prepared['mode']}",
        f"--cc={prepared['driver']}", f"--cxx={prepared['driver']}", f"--ld={prepared['linker']}",
        f"--vs_toolset={prepared['toolset']}", f"--vs_sdkver={prepared['sdk']}",
        "--runtimes=" + ("MT" if prepared["crt"] != "MT" else "MD"),
    ], local, bad_env)
    assert bad.returncode and "runtimes" in bad.stdout and prepared["key"] in bad.stdout, bad.stdout
    assert "compiling." not in bad.stdout, bad.stdout
    return {
        "configuration": prepared["key"], "compiler": prepared["driver"],
        "language": prepared["language"], "crt": prepared["crt"], "mode": prepared["mode"],
        "modules": [str(item) for item in artifacts], "consumer_libraries": core["archives"],
        "clean": "pass", "incremental": "pass", "stale_crt_rejected": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, required=True)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--conan-home", type=Path)
    parser.add_argument("--work", type=Path, default=ROOT / "build/q/x")
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    # Retain transcripts' referenced outputs for comparison across profiles.
    directory = Path(tempfile.mkdtemp(prefix="r", dir=args.work.resolve()))
    print(json.dumps(verify(args, directory), indent=2))


if __name__ == "__main__":
    sys.exit(main())
