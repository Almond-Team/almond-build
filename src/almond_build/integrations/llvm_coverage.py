"""Collect and merge LLVM source coverage for one identified executable."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from almond_build.integrations.conan_graph import read_json, run_logged, write_json
from almond_build.integrations.tools import artifact_sha256
from almond_build.integrations.windows import SetupError

KIND = "llvm-source-coverage"


def require_frontend_profile(llvm, profile, log):
    result = run_logged([llvm / "llvm-profdata.exe", "show", "--counts", profile], log)
    if "Instrumentation level: Front-end" not in result.stdout:
        raise SetupError(f"{profile} has an incompatible profile type. Expected {KIND}. See {log}.")


def collect(executable, llvm, configuration, cases, output, env):
    output.mkdir(parents=True, exist_ok=False)
    binary = artifact_sha256(executable)
    profiles = []
    for case, arguments in cases:
        template = output / f"{case}-%p.profraw"
        run_logged([executable, *arguments], output / f"{case}-run.log",
                   env=env | {"LLVM_PROFILE_FILE": template.as_posix()})
        matches = list(output.glob(f"{case}-*.profraw"))
        if len(matches) != 1:
            raise SetupError(f"Expected one independent raw profile for {case} at {template}.")
        profile = matches[0]
        require_frontend_profile(llvm, profile, output / f"{case}-profile.log")
        profiles.append({"case": case, "file": profile.name, "sha256": artifact_sha256(profile)})
    if artifact_sha256(executable) != binary:
        raise SetupError(f"Coverage executable changed during collection: {executable}")
    manifest = output / "coverage-inputs.json"
    write_json(manifest, {"kind": KIND, "configuration": configuration, "binary_sha256": binary,
                          "profiles": profiles})
    return manifest


def coverage_inputs(executable, configuration, manifests):
    binary = artifact_sha256(executable)
    profiles = []
    for manifest in manifests:
        try:
            data = read_json(manifest)
        except ValueError as error:
            raise SetupError(f"Invalid profile type in {manifest}. Expected a {KIND} input manifest.") from error
        if not isinstance(data, dict):
            raise SetupError(f"Invalid profile type in {manifest}. Expected a {KIND} input manifest.")
        if data.get("kind") != KIND:
            raise SetupError(f"Profile type {data.get('kind')!r} in {manifest}; expected {KIND}.")
        if data.get("binary_sha256") != binary:
            raise SetupError(f"Profile binary ID {data.get('binary_sha256')} in {manifest} "
                             f"does not match {executable} ({binary}).")
        if data.get("configuration") != configuration:
            raise SetupError(f"Profile configuration {data.get('configuration')!r} in {manifest}; "
                             f"expected {configuration}.")
        for entry in data["profiles"]:
            name = entry["file"]
            if name != Path(name).name or not name.endswith(".profraw"):
                raise SetupError(f"Invalid raw profile {name!r} in {manifest}.")
            profile = manifest.parent / name
            if artifact_sha256(profile) != entry["sha256"]:
                raise SetupError(f"Raw profile identity changed for {profile}.")
            profiles.append(profile.resolve())
    if not profiles or len(profiles) != len(set(profiles)):
        raise SetupError("Coverage requires distinct input profiles.")
    return binary, profiles


def llvm_export(llvm, executable, indexed, output, *, include=(), exclude=()):
    command = [llvm / "llvm-cov.exe", "export", executable, f"--instr-profile={indexed}"]
    command.extend(f"--ignore-filename-regex={pattern}" for pattern in exclude)
    if include:
        command.extend(["--sources", *include])
    result = run_logged(command, output)
    if "mismatched data" in result.stderr.lower() or "hash mismatch" in result.stderr.lower():
        raise SetupError(f"LLVM found incompatible coverage data for {executable}. See {output}.")
    data = json.loads(result.stdout)
    if include or exclude:
        # LLVM filters file summaries but can still export functions from omitted files.
        for item in data["data"]:
            filenames = {Path(file["filename"]) for file in item["files"]}
            item["functions"] = [
                function for function in item["functions"]
                if function["filenames"] and Path(function["filenames"][0]) in filenames
            ]
    return data


def merge(executable, llvm, configuration, manifests, output, *, include=(), exclude=()):
    binary, profiles = coverage_inputs(executable, configuration, manifests)
    output.mkdir(parents=True, exist_ok=False)
    for index, profile in enumerate(profiles):
        require_frontend_profile(llvm, profile, output / f"input-{index}-profile.log")
    indexed = output / "coverage.profdata"
    run_logged([llvm / "llvm-profdata.exe", "merge", "-sparse", "--failure-mode=any",
                *profiles, "-o", indexed], output / "merge.log")
    data = llvm_export(llvm, executable, indexed, output / "export.log", include=include, exclude=exclude)
    if artifact_sha256(executable) != binary:
        raise SetupError(f"Coverage executable changed during export: {executable}")
    data["almond"] = {"kind": KIND, "configuration": configuration, "binary_sha256": binary,
                      "included_sources": list(map(str, include)), "excluded_patterns": list(exclude)}
    report = output / "coverage.json"
    write_json(report, data)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--profile", type=Path, action="append", help="coverage-inputs.json")
    inputs.add_argument("--collect", action="store_true", help="Run the binary and produce an input manifest")
    parser.add_argument("--selection", type=Path, required=True, help="selection.json for the instrumented binary")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source", type=Path, action="append", default=[], help="Include this mapped source file")
    parser.add_argument("--exclude", action="append", default=[], help="LLVM path exclusion expression")
    parser.add_argument("arguments", nargs=argparse.REMAINDER, help="Arguments for --collect after --")
    args = parser.parse_args()
    try:
        selected = read_json(args.selection)
        if selected.get("mode") != "coverage":
            raise SetupError("Coverage export requires a coverage selection.")
        llvm = Path(selected["compiler_path"]).parent
        if args.collect:
            program = args.arguments[1:] if args.arguments[:1] == ["--"] else args.arguments
            report = collect(args.binary.resolve(), llvm, selected["key"], [("run", program)],
                             args.output.resolve(), os.environ)
        else:
            if args.arguments:
                raise SetupError("Program arguments require --collect.")
            report = merge(args.binary.resolve(), llvm, selected["key"], args.profile, args.output.resolve(),
                           include=args.source, exclude=args.exclude)
    except (SetupError, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        print(f"llvm-coverage: {error}", file=sys.stderr)
        return 1
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
