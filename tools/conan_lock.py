"""Prepare a candidate Conan lock and compare it with the checked-in resolution."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from . import _checkout
else:
    import _checkout

from almond_build.integrations.conan_graph import (
    Conan, dependency_edges, graph_error, package_records, profiles, python_requires, write_json,
)
from almond_build.integrations.configuration import write_text
from almond_build.integrations.windows import SetupError


def resolution(report):
    return {
        "error": graph_error(report), "packages": package_records(report),
        "dependency_edges": dependency_edges(report), "python_requires": python_requires(report),
    }


def changes(before, after):
    old, new = (
        {(row["context"], row["reference"].split("/", 1)[0]): row for row in report["packages"]}
        for report in (before, after)
    )
    return [{"before": old.get(key), "after": new.get(key)}
            for key in sorted(old.keys() | new.keys()) if old.get(key) != new.get(key)]


def resolve_profile(conan, args, profile_dir, source, staged, artifacts, remote, unlocked):
    profile_arguments = profiles(profile_dir)
    artifacts.mkdir(parents=True, exist_ok=True)
    for path in profile_arguments[1::2]:
        shutil.copyfile(path, artifacts / path.name)
    arguments = [*profile_arguments, *remote]
    consumer = args.consumer.resolve()
    old = resolution(conan.graph(consumer, [*arguments, "--lockfile", source], artifacts / "before.json"))
    result = conan.run("lock", "create", consumer, *arguments, *unlocked, "--lockfile-out", staged,
                       log=artifacts / "lock.log", check=False)
    current = unlocked if result.returncode else ["--lockfile", staged]
    new = resolution(conan.graph(consumer, [*arguments, *current], artifacts / "after.json"))
    if result.returncode and not new["error"]:
        new["error"] = result.stderr.strip() or "Conan failed to create the candidate lockfile."
    return {
        "profile_dir": str(profile_dir.resolve()), "before": old, "after": new,
        "changed_packages": changes(old, new),
    }


def prepare(args):
    source = args.lockfile.resolve(strict=True)
    output = args.output.resolve()
    candidate = output / "candidate.lock"
    if source == candidate.resolve():
        raise SetupError("Choose an output directory separate from the current lockfile.")
    conan = Conan(args.home)
    remote = ["--remote", args.remote] if args.remote else ["--no-remote"]
    unlocked = ["--lockfile=", *(["--update"] if args.remote else [])]
    report = {"current_lock": str(source), "candidate_lock": str(candidate), "profiles": []}
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="locks-", dir=output) as temp:
        working = Path(temp)
        lockfiles = []
        failed = []
        for index, directory in enumerate(args.profile_dir, start=1):
            artifacts = output / f"{index:02d}-{directory.resolve().name}"
            staged = working / f"{index}.lock"
            entry = resolve_profile(conan, args, directory, source, staged, artifacts, remote, unlocked)
            report["profiles"].append(entry)
            write_json(output / "changes.json", report)
            if entry["before"]["error"] or entry["after"]["error"]:
                failed.append(str(directory))
            else:
                lockfiles.append(staged)

        if failed:
            raise SetupError(f"Conan resolution failed for {', '.join(failed)}. See {output / 'changes.json'}.")
        merged = working / "merged.lock"
        conan.run("lock", "merge", *(arg for lock in lockfiles for arg in ("--lockfile", lock)),
                  "--lockfile-out", merged, log=output / "merge.log")
        write_text(candidate, merged.read_text(encoding="utf-8"))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--consumer", required=True, type=Path)
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--profile-dir", required=True, action="append", type=Path)
    parser.add_argument("--lockfile", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--remote", help="Named Conan remote. By default resolve from the selected cache.")
    args = parser.parse_args()
    try:
        report = prepare(args)
    except (SetupError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"conan_lock: {error}", file=sys.stderr)
        return 1
    for entry in report["profiles"]:
        print(f"{entry['profile_dir']}: {len(entry['changed_packages'])} changed package(s)")
    print(args.output.resolve() / "changes.json")


if __name__ == "__main__":
    sys.exit(main())
