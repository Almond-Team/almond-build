"""Replay baseline, LTO, PGO, and SPGO on the Windows COFF fixture."""

import argparse
import json
import platform
import subprocess
import sys
from pathlib import Path
from statistics import median

from optimization_fixture import (
    DISTRIBUTIONS, OPTIMIZATIONS, REPLAY_ROUNDS, REPLAY_SAMPLES, SOURCE, Fixture, fingerprint,
)
from optimization_pgo import build_training, train, use, verify_incompatible
from optimization_spgo import qualify_spgo
from verify_windows import verify_pdb

from almond_build.integrations.conan_graph import Conan, package_records, packages, profiles, read_json, run_logged, write_json
from almond_build.integrations.configuration import discover_profile_environment, write_profiles
from almond_build.integrations.tools import DEFAULT_MANIFEST, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments, discover_windows


def verify_conan_archives(fixture, uses):
    profile_dir = Path(write_profiles(fixture.root / "profiles", fixture.selected, fixture.windows)["directory"])
    conan = Conan(fixture.root / "c")
    receipts = []
    for build in uses:
        original = Path(build["archive"]["path"])
        work = original.parent / "conan-consumer"
        work.mkdir()
        profile_hash = build["settings"]["profile_sha256"]
        installed = conan.run(
            "export-pkg", SOURCE, *profiles(profile_dir), "--no-remote", "--format=json",
            "-o:h", f"almond-qualification-pgo/*:profile_sha256={profile_hash}",
            "-c:h", f"user.almond:fixture_archive={original.as_posix()}",
            "-c:h", f"user.almond:fixture_archive_sha256={build['archive']['sha256']}",
            log=work / "export-pkg.log",
        )
        graph = json.loads(installed.stdout)
        write_json(work / "conan-graph.json", graph)
        records = package_records(graph)
        if len(records) != 1 or not records[0]["full_reference"] or records[0]["options"].get(
                "profile_sha256") != profile_hash:
            raise SetupError(f"Conan did not encode the PGO package identity. See {work}.")
        node = packages(graph)[0]
        archive = Path(node["package_folder"]) / "lib/kernel.lib"
        if fingerprint(archive)["sha256"] != build["archive"]["sha256"]:
            raise SetupError(f"The Conan archive differs from the optimized archive: {archive}")
        exe = work / "workload.exe"
        pdb = exe.with_suffix(".pdb")
        run_logged([*fixture.link, f"/lldltocache:{work / 'cache'}", f"/OUT:{exe}", f"/PDB:{pdb}",
                    original.with_name("main.obj"), archive, "kernel32.lib"],
                   work / "link.log", cwd=work, env=fixture.env)
        replay = {"exe": fingerprint(exe), "pdb": verify_pdb(exe, pdb, fixture.llvm, work, fixture.env)}
        replay["result"] = [fixture.run(replay, distribution, 3, f"run-{distribution}.log")
                            for distribution in DISTRIBUTIONS]
        # Inspect the profile metadata as well as file hashes, which also include debug paths.
        dis = run_logged([fixture.llvm / "clang.exe", "-S", "-emit-llvm", "-x", "ir",
                          original.with_name("kernel.obj"), "-o", "-"],
                         work / "kernel.ll", cwd=work, env=fixture.env)
        weights = [line.partition(" = ")[2] for line in dis.stdout.splitlines()
                   if '!"branch_weights"' in line or '!"function_entry_count"' in line]
        if not weights:
            raise SetupError(f"No profile metadata in {original}.")
        receipts.append({**records[0], "archive": fingerprint(archive), "optimization_weights": weights,
                         "consumer": replay})
    for field in ("package_id", "full_reference"):
        if len({receipt[field] for receipt in receipts}) != len(uses):
            raise SetupError(f"Distinct training profiles produced the same Conan {field}.")
    if len({item["archive"]["sha256"] for item in receipts}) != len(uses) or len({
            tuple(item["optimization_weights"]) for item in receipts}) != len(uses):
        raise SetupError("The different training workloads did not change LLVM profile weights and archives.")
    write_json(fixture.root / "profile-packages.json", {"variants": receipts})
    return receipts


def compare(fixture, legacy):
    variants = {mode: fixture.build(mode, mode) for mode in OPTIMIZATIONS[fixture.compiler]}
    lto = "lto-full" if fixture.compiler == "msvc" else "lto-thin"
    instrumented = build_training(fixture, lto)
    preferred = train(fixture, instrumented, "typical")
    variants["lto+pgo"] = use(fixture, preferred, lto)
    rejected = verify_incompatible(fixture, preferred, variants["baseline"])
    proofs = {"incompatible_training": rejected}
    if fixture.compiler == "msvc" and legacy is not None:
        proofs["incompatible_ltcg"] = fixture.verify_legacy_archive(variants["lto-full"], legacy)
    if fixture.compiler == "clang-cl":
        alternative = train(fixture, instrumented, "mixed")
        changed = use(fixture, alternative, lto)
        proofs["package_identities"] = verify_conan_archives(fixture, [variants["lto+pgo"], changed])

    labels = list(variants)
    comparisons = {}
    for distribution in DISTRIBUTIONS:
        warm = {name: fixture.run(build, distribution, 16, f"warm-{distribution}.log")
                for name, build in variants.items()}
        checksum = warm["baseline"]["checksum"]
        if any(result["checksum"] != checksum for result in warm.values()):
            raise SetupError(f"Warm-up checksums differ on {distribution}.")
        samples = {name: [] for name in variants}
        for i in range(REPLAY_SAMPLES):
            for name in labels[i % len(labels):] + labels[:i % len(labels)]:
                result = fixture.run(variants[name], distribution, REPLAY_ROUNDS, f"replay-{distribution}-{i}.log")
                if result["checksum"] != checksum:
                    raise SetupError(f"{name} changed the checksum on {distribution} sample {i}.")
                samples[name].append(result["seconds"])
        base = median(samples["baseline"])
        comparisons[distribution] = {
            "checksum": checksum, "rounds": REPLAY_ROUNDS,
            "timings": {name: {"samples_seconds": times, "median_seconds": median(times),
                               "time_change_vs_baseline_percent": (median(times) / base - 1) * 100}
                        for name, times in samples.items()},
        }
    return {"machine": platform.platform(), "toolchain": fixture.inputs, "builds": variants,
            "training": preferred, "comparisons": comparisons, **proofs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("action", choices=("build", "train", "use", "compare", "spgo"))
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--compiler", choices=tuple(OPTIMIZATIONS), default="msvc")
    parser.add_argument("--cppstd", choices=(20, 23), type=int, default=20)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--optimization", choices=("baseline", "lto-full", "lto-thin"))
    parser.add_argument("--distribution", choices=DISTRIBUTIONS, default="typical")
    parser.add_argument("--training", type=Path, help="training.json for a separate PGO-use run")
    parser.add_argument("--legacy-msvc-toolset", help="Installed older toolset for the LTCG negative control")
    parser.add_argument("--xperf", type=Path, help="Path to installed Windows Performance Toolkit xperf.exe")
    parser.add_argument("--capture-receipt", type=Path, help="Convert and reuse a prior spgo capture.json")
    args = parser.parse_args()
    if args.action == "use" and not args.training:
        parser.error("use requires --training")
    try:
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        work = args.work.resolve()
        work.mkdir(parents=True, exist_ok=False)
        fixture = Fixture(windows, args.compiler, args.cppstd, work)
        best_lto = "lto-full" if args.compiler == "msvc" else "lto-thin"
        if args.action == "spgo":
            xperf = args.xperf or Path("C:/Program Files (x86)/Windows Kits/10/Windows Performance Toolkit/xperf.exe")
            result = qualify_spgo(fixture, xperf.resolve(), args.capture_receipt)
        elif args.action == "compare":
            legacy = None
            if args.legacy_msvc_toolset:
                args.msvc_toolset = args.legacy_msvc_toolset
                legacy = discover_windows(args)
            result = compare(fixture, legacy)
        elif args.action == "train":
            built = build_training(fixture, args.optimization or best_lto)
            result = train(fixture, built, args.distribution)
        else:
            if args.action == "use":
                receipt = read_json(args.training)
                result = use(fixture, receipt, args.optimization or receipt["optimization"])
            else:
                variant = args.optimization or "baseline"
                result = fixture.build(variant, variant)
            result["runs"] = [fixture.run(result, name, 32, f"check-{name}.log") for name in DISTRIBUTIONS]
        write_json(work / f"{args.action}.json", result)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-optimization: {error}", file=sys.stderr)
        return 1
    print(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
