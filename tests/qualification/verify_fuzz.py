"""Verify bounded clang-cl/libFuzzer arithmetic and replay a deliberate test failure."""

import argparse
import subprocess
import sys
from pathlib import Path

from verify_windows import ROOT, native_commands, verify_pdb

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


SOURCE = ROOT / "examples/qualification/analysis/fuzz_arithmetic.cpp"
FAILURE = "controlled qualification failure: square scaling"
FAILURE_ENV = "ALMOND_TEST_BAD_SCALE"


def verify(windows, work):
    selected = configuration(windows, "clang-cl", 20, "asan", "dynamic")
    compiler, linker, env = native_commands(windows, selected)
    env.pop(FAILURE_ENV, None)
    driver = Path(selected["compiler_path"])
    resource = run_logged([driver, "/clang:-print-resource-dir"],
                          work / "llvm-resource-dir.log").stdout.strip()
    runtime = Path(resource) / "lib/windows/clang_rt.fuzzer-x86_64.lib"
    if not runtime.is_file() or selected["crt"] != "MD":
        raise SetupError(f"Expected clang-cl libFuzzer and the dynamic release CRT. Runtime: {runtime}")

    obj = work / "arithmetic.obj"
    binary = work / "arithmetic.exe"
    pdb = binary.with_suffix(".pdb")
    compile_command = [*compiler, "/clang:-fsanitize=fuzzer-no-link", f"/Fo{obj}", SOURCE]
    link_command = [*linker, "/SUBSYSTEM:CONSOLE", "/INCLUDE:main", f"/OUT:{binary}", f"/PDB:{pdb}", obj, runtime,
                    "psapi.lib", "advapi32.lib", "shell32.lib"]
    run_logged(compile_command, work / "compile.log", cwd=work, env=env)
    run_logged(link_command, work / "link.log", cwd=work, env=env)
    symbols = verify_pdb(binary, pdb, driver.parent, work, env)

    corpus = work / "corpus"
    corpus.mkdir()
    seed = bytes([42])
    (corpus / "scale").write_bytes(seed)
    smoke_args = [binary, "-seed=1729", "-runs=1000", "-max_total_time=5",
                  "-timeout=2", "-max_len=64", corpus]
    smoke = run_logged(smoke_args, work / "smoke.log", cwd=work, env=env)
    if "DONE" not in smoke.stderr + smoke.stdout:
        raise SetupError("Expected libFuzzer to finish the bounded numerical workload.")

    artifact = work / "scale-failure"
    repro_env = {**env, FAILURE_ENV: "1"}
    failure_args = [binary, "-seed=1729", "-runs=3", "-max_total_time=5",
                    "-timeout=2", f"-exact_artifact_path={artifact}", corpus]
    failure = run_logged(failure_args, work / "controlled-failure.log", cwd=work, env=repro_env, check=False)
    if failure.returncode == 0 or FAILURE not in failure.stderr or not artifact.is_file():
        raise SetupError("The controlled numerical failure did not produce an input artifact.")
    if artifact.read_bytes() != seed:
        raise SetupError("Expected the one-byte controlled input.")
    digest = artifact_sha256(binary)
    replay_args = [binary, "-runs=1", "-timeout=2", artifact]
    replay = run_logged(replay_args, work / "replay.log", cwd=work, env=repro_env, check=False)
    if replay.returncode == 0 or FAILURE not in replay.stderr or artifact_sha256(binary) != digest:
        raise SetupError("Replay did not reproduce the controlled failure with the same executable.")
    write_json(work / "fuzzer.json", {
        "configuration": selected, "compile": list(map(str, compile_command)),
        "link": list(map(str, link_command)), "pdb": symbols, "binary_sha256": digest,
        "smoke": list(map(str, smoke_args)), "input": str(artifact),
        "input_sha256": artifact_sha256(artifact), "replay": list(map(str, replay_args)),
        "replay_environment": {FAILURE_ENV: "1"}, "replay_exit": replay.returncode,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    try:
        work = args.work.resolve()
        work.mkdir(parents=True, exist_ok=False)
        verify(discover_profile_environment(args, read_manifest(args.manifest)), work)
    except (OSError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-fuzz: {error}", file=sys.stderr)
        return 1
    print(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
