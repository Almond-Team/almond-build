"""Generate and validate the instrumented PGO profiles for the COFF fixture."""

import copy
import re
import shutil
from pathlib import Path

from optimization_fixture import TRAINING_ROUNDS, fingerprint, identity
from verify_windows import verify_pdb

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.windows import SetupError


def build_training(fixture, optimization):
    if fixture.compiler == "msvc":
        if optimization != "lto-full":
            raise SetupError("MSVC instrumentation requires the fixture's lto-full configuration.")
        return fixture.build("pgo-generate", optimization, link_flags=("/GENPROFILE:PGD=workload.pgd",))
    resource = run_logged([fixture.cc[0], "/clang:--print-resource-dir"], None, env=fixture.env).stdout.strip()
    runtime = Path(resource) / "lib/windows/clang_rt.profile-x86_64.lib"
    if not runtime.is_file():
        raise SetupError(f"LLVM PGO runtime is missing: {runtime}")
    return fixture.build("pgo-generate", optimization, compile_flags=("/clang:-fprofile-generate",),
                         link_flags=(str(runtime),))


def train(fixture, build, distribution):
    output = fixture.root / f"profile-{distribution}"
    output.mkdir()
    executable = Path(build["exe"]["path"])
    msvc = fixture.compiler == "msvc"
    paths = [output / f"training-{i}.profraw" for i in range(2)]
    measurements = []
    for i, raw in enumerate(paths):
        environment = {**fixture.env, "VCPROFILE_PATH": str(output), "LLVM_PROFILE_FILE": str(raw)}
        measurements.append(fixture.run(build, distribution, TRAINING_ROUNDS, f"train-{distribution}-{i}.log",
                                        environment))
    if msvc:
        paths = sorted(output.glob("workload!*.pgc"))
    if len(paths) != len(measurements) or not all(path.is_file() and path.stat().st_size for path in paths):
        raise SetupError(f"Expected {len(measurements)} nonempty input profiles in {output}.")

    profile_dir = output / "merged"
    profile_dir.mkdir()
    if msvc:
        profile = profile_dir / "workload.pgd"
        shutil.copyfile(executable.with_suffix(".pgd"), profile)
        tool = fixture.msvc / "pgomgr.exe"
        run_logged([tool, "/merge", *paths, profile], output / "merge.log", cwd=output, env=fixture.env)
        summary = run_logged([tool, "/summary", profile], output / "summary.log", cwd=output, env=fixture.env)
        populated = "almond::qualification::optimization::process" in summary.stdout
    else:
        profile = profile_dir / "workload.profdata"
        tool = fixture.llvm / "llvm-profdata.exe"
        run_logged([tool, "merge", "-o", profile, *paths], output / "merge.log", cwd=output, env=fixture.env)
        summary = run_logged([tool, "show", "--all-functions", "--counts", profile], output / "summary.log",
                             cwd=output, env=fixture.env)
        populated = bool(re.search(r"optimization@qualification@almond[\s\S]{0,250}?Block counts: \[[^]]*[1-9]",
                                   summary.stdout))
    if not populated or not profile.is_file() or not profile.stat().st_size:
        raise SetupError(f"Profile does not record process() counters. See {output / 'summary.log'}.")
    binding = {
        "kind": "instrumented-pgo",
        "inputs": fixture.inputs, "optimization": build["settings"]["optimization"],
        "training_build": build, "distribution": distribution, "measurements": measurements,
        "profiler": fingerprint(tool), "raw": [fingerprint(path) for path in paths],
        "profile": fingerprint(profile),
    }
    receipt = {**binding, "identity": identity(binding)}
    write_json(output / "training.json", receipt)
    return receipt


def validate_training(fixture, receipt, optimization):
    if receipt["kind"] != "instrumented-pgo" or receipt["inputs"] != fixture.inputs:
        raise SetupError("PGO training does not match the selected toolchain, ABI, or workload sources.")
    if receipt["optimization"] != optimization:
        raise SetupError(f"PGO training does not match the requested {optimization} optimization.")
    if receipt["identity"] != identity({key: value for key, value in receipt.items() if key != "identity"}):
        raise SetupError("PGO training receipt identity has changed.")
    build = receipt["training_build"]
    artifacts = [("training EXE", build["exe"]), ("training PDB", build["pdb"]),
                 ("profile", receipt["profile"]), ("profiler", receipt["profiler"])]
    artifacts.extend(("raw profile input", item) for item in receipt["raw"])
    for name, item in artifacts:
        path = Path(item["path"])
        if not path.is_file() or fingerprint(path)["sha256"] != item["sha256"]:
            raise SetupError(f"PGO {name} is missing or has changed: {path}")
    executable = Path(build["exe"]["path"])
    verify_pdb(executable, Path(build["pdb"]["path"]), fixture.llvm, executable.parent, fixture.env)
    return Path(receipt["profile"]["path"])


def use(fixture, receipt, optimization):
    profile = validate_training(fixture, receipt, optimization)
    profile_hash = receipt["profile"]["sha256"]
    if fixture.compiler == "msvc":
        working = fixture.root / f"use-{receipt['distribution']}-{profile_hash[:16]}"
        working.mkdir()
        pgd = working / profile.name
        shutil.copyfile(profile, pgd)
        applied = fixture.build(f"pgo-use-{receipt['distribution']}", optimization, profile_hash=profile_hash,
                                link_flags=(f"/USEPROFILE:PGD={pgd}",))
        log = Path(applied["exe"]["path"]).with_name("link.log").read_text(encoding="utf-8")
        if not re.search(r"[1-9]\d* of \d+ functions .* were optimized using profile data", log):
            raise SetupError(f"MSVC did not report applying PGO: {applied['exe']['path']}")
        applied["linker_working_profile"] = fingerprint(pgd)
    else:
        applied = fixture.build(
            f"pgo-use-{receipt['distribution']}", optimization, profile_hash=profile_hash,
            compile_flags=(f"/clang:-fprofile-use={profile}", "/clang:-Werror=profile-instr-out-of-date"),
        )
    if fingerprint(profile)["sha256"] != profile_hash:
        raise SetupError(f"The linker modified the sealed PGO profile: {profile}")
    applied["training_identity"] = receipt["identity"]
    write_json(Path(applied["exe"]["path"]).with_name("build.json"), applied)
    return applied


def verify_incompatible(fixture, receipt, different_build):
    bad = copy.deepcopy(receipt)
    # Substitute a genuine executable from another configuration at the training path.
    different_exe = different_build["exe"]["path"]
    bad["training_build"]["exe"]["path"] = different_exe
    bad["identity"] = identity({key: value for key, value in bad.items() if key != "identity"})
    try:
        validate_training(fixture, bad, receipt["optimization"])
    except SetupError as error:
        if not str(error).startswith("PGO training EXE is missing or has changed:"):
            raise
        return {"rejected_exe": fingerprint(Path(different_exe)), "diagnostic": str(error)}
    raise SetupError("PGO accepted an executable from a different build.")
