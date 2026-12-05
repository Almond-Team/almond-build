"""Verify a locked consumer in two clean Git workspaces with editable submodules."""

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from verify_delivery import APPROVED, FIXTURES, ROOT, executable, require_packaged, store_graph

from almond_build.integrations.conan_graph import (
    Conan, graph_error, packages, profiles, read_json, run_logged, write_json,
)
from almond_build.integrations.windows import SetupError
from conan_workspace import workspace_conan

GIT = ["git", "-c", "core.autocrlf=false", "-c", "user.name=Almond Qualification",
       "-c", "user.email=qualification@example.invalid", "-c", "commit.gpgsign=false"]
PRIVATE = "almond-qual-private/0.1"
NATIVE = "almond-qual-native/0.1"


def commit_fixture(repository):
    run_logged([*GIT, "add", "."], None, cwd=repository)
    run_logged([*GIT, "commit", "-m", "Qualification fixture"], None, cwd=repository)


def clone_fixture(work):
    parent = work / "src"
    shutil.copytree(FIXTURES / "consumer", parent,
                    ignore=shutil.ignore_patterns(".xmake", "__pycache__"))
    (parent / ".gitignore").write_text("/build/\n.xmake/\n", encoding="utf-8")
    run_logged([*GIT, "init", "-b", "main"], None, cwd=parent)
    manifest = {}
    for ref, name in APPROVED.items():
        repository = work / name
        shutil.copytree(FIXTURES / name, repository,
                        ignore=shutil.ignore_patterns(".xmake", "__pycache__"))
        run_logged([*GIT, "init", "-b", "main"], None, cwd=repository)
        commit_fixture(repository)
        relative = f"vendor/{name}"
        run_logged([*GIT, "-c", "protocol.file.allow=always", "submodule", "add",
                    repository, relative], None, cwd=parent)
        manifest[ref] = relative
    write_json(parent / "almond-editables.json", manifest)
    commit_fixture(parent)
    clones = (work / "a", work / "b")
    for clone in clones:
        run_logged([*GIT, "-c", "protocol.file.allow=always", "clone", "--recurse-submodules",
                    parent, clone], work / "report" / f"clone-{clone.name}.log")
    return clones


def editable(action, workspace, report):
    result = run_logged([sys.executable, "-B", ROOT / "scripts/conan_workspace.py", action,
                         "--workspace", workspace], report)
    return json.loads(result.stdout)


def consumer_arguments(workspace, profile):
    return [*profiles(profile), "--no-remote", "--lockfile", workspace / "conan.lock"]


def build_consumer(conan, workspace, arguments, out, report, *expected):
    conan.run("build", workspace, *arguments, "--build=editable", "-of", out,
              log=report.with_suffix(".log"))
    exe, metadata = executable(out)
    run_logged([exe, *expected], report.with_name(f"{report.name}-run.log"), cwd=exe.parent, env=conan.env)
    return read_json(metadata / "almond-deps.json")


def check_checkout(conan, workspace, arguments, report):
    graph = conan.graph(workspace, arguments, report)
    if graph_error(graph):
        raise SetupError(f"Editable graph error: {graph_error(graph)}")
    actual = {node["ref"].split("#", 1)[0]: Path(node["recipe_folder"]).resolve()
              for node in packages(graph) if node["binary"] == "Editable"}
    expected = {ref: workspace / "vendor" / path for ref, path in APPROVED.items()}
    if actual != expected:
        raise SetupError(f"{conan.home} resolved {actual}, expected {expected}.")


def component_paths(metadata, workspace, registrations, mode):
    core = metadata["components"]["almond-qual-native::core"]
    headers = [Path(item) for item in core["includedirs"]]
    modules = [Path(item) for item in core["modules"]]
    archives = [Path(item) for item in core["archives"]]
    if headers != [workspace / "vendor/native/core/include"] or core["defines"] != ["ALMOND_CORE_LEVEL=2"]:
        raise SetupError(f"Unexpected editable public interface: {core}")
    if len(modules) != 2 or any(path.parent != workspace / "vendor/native/modules" for path in modules):
        raise SetupError(f"Consumer did not import modules from editable sources: {modules}")
    expected = [(Path(registrations[ref]["output_folder"]) / f"build-{mode}", filename)
                for ref, filename in ((NATIVE, "almond_qual_core.lib"), (PRIVATE, "almond_qual_private.lib"))]
    if len(archives) != len(expected) or any(
        not path.is_relative_to(directory) or path.name != filename or not path.is_file()
        for path, (directory, filename) in zip(archives, expected)
    ):
        raise SetupError(f"Editable artifacts do not match {mode}: {archives}")
    return [str(path) for path in archives]


def changed_package(args, workspace, report, output):
    conan = Conan(args.work / "repacked", xmake_root=args.work / "xg")
    conan.run("cache", "restore", args.archive, log=report / "repack-restore.log")
    arguments = [*profiles(args.profile_dir), "--no-remote", "--lockfile="]
    for ref, name in APPROVED.items():
        conan.run("create", workspace / "vendor" / name, *arguments, f"--build={ref}",
                  log=report / f"repack-{name}.log")
    build_consumer(conan, workspace, arguments, output, report / "repacked", "changed")
    resolution = store_graph(conan, workspace, arguments, report / "repacked-graph.json", "debug")
    require_packaged(resolution)
    return resolution


def verify(args):
    args.work.mkdir(parents=True, exist_ok=False)
    report = args.work / "report"
    workspace, other = clone_fixture(args.work)
    conan = workspace_conan(workspace)
    second = workspace_conan(other)
    for current, log in ((conan, "a"), (second, "b")):
        current.run("cache", "restore", args.archive, log=report / f"restore-{log}.log")
    debug = consumer_arguments(workspace, args.profile_dir)
    release = consumer_arguments(workspace, args.release_profile_dir)
    output = workspace / "build/use"
    debug_output, release_output = output / "d", output / "r"
    packaged = build_consumer(conan, workspace, debug, debug_output, report / "cached-before")

    active = editable("enable", workspace, report / "enable-a.json")
    again = editable("enable", workspace, report / "enable-again.json")
    other_active = editable("enable", other, report / "enable-b.json")
    if active != again or active == other_active:
        raise SetupError("Expected repeatable registration and separate Conan homes.")
    check_checkout(conan, workspace, debug, report / "editable-a.json")
    check_checkout(second, other, consumer_arguments(other, args.profile_dir), report / "editable-b.json")

    release_metadata = build_consumer(conan, workspace, release, release_output, report / "release")
    release_paths = component_paths(release_metadata, workspace, active["editables"], "release")
    rejected = conan.run("build", workspace, *debug, "--build=never", "-of", debug_output,
                         log=report / "missing-debug.log", check=False)
    diagnostic = rejected.stderr + rejected.stdout
    if not rejected.returncode or any(
        item not in diagnostic for item in (NATIVE, "almond_qual_core.lib", "build-debug", "-debug-")
    ):
        raise SetupError(f"Expected an actionable missing Debug artifact diagnostic. See {report}.")

    debug_metadata = build_consumer(conan, workspace, debug, debug_output, report / "debug")
    debug_paths = component_paths(debug_metadata, workspace, active["editables"], "debug")
    if set(debug_paths) & set(release_paths):
        raise SetupError("Debug and Release share editable artifacts.")
    transcript = (report / "debug.log").read_text(encoding="utf-8")
    first = transcript.find("Rewriting files of editable package 'almond-qual-private'")
    last = transcript.find("Rewriting files of editable package 'almond-qual-native'")
    if not 0 <= first < last:
        raise SetupError("Conan did not build the private dependency before its editable consumer.")

    detail = workspace / "vendor/private/src/detail.cpp"
    original = detail.read_text(encoding="utf-8")
    changed = original.replace("return 40;", "return 41;")
    if changed == original:
        raise SetupError(f"Could not change the qualification value in {detail}.")
    # Xmake compares source modification times at one-second granularity.
    time.sleep(1.1)
    detail.write_text(changed, encoding="utf-8")
    build_consumer(conan, workspace, debug, debug_output, report / "changed", "changed")
    disabled = editable("disable", workspace, report / "disable-a.json")
    if disabled["editables"]:
        raise SetupError(f"Editable registration still present: {disabled}")
    returned = build_consumer(conan, workspace, debug, debug_output, report / "cached-after")
    if packaged != returned:
        raise SetupError("Disabling editables did not restore the original library metadata.")
    check_checkout(second, other, consumer_arguments(other, args.profile_dir), report / "still-editable-b.json")
    repacked = changed_package(args, workspace, report, workspace / "build/repacked")
    write_json(report / "editable.json", {
        "status": "pass", "workspace_a": active, "workspace_b": other_active,
        "debug_archives": debug_paths, "release_archives": release_paths,
        "missing_debug": str(report / "missing-debug.log"), "repacked": repacked,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--profile-dir", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--release-profile-dir", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--archive", required=True, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    try:
        verify(args)
    except (SetupError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"verify_editable: {error}", file=sys.stderr)
        return 1
    print(args.work / "report")


if __name__ == "__main__":
    sys.exit(main())
