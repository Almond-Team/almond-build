"""Verify release inventory, SBOM provenance and offline package replay."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath

from verify_blas import build_arguments, provider_arguments
from verify_release import EIGEN, FIXTURE, OPENBLAS, RELEASE, package_path, resolved
from verify_windows import ROOT

from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.conan_graph import Conan, packages, profiles, read_json, run_logged, write_json
from almond_build.release import (
    bzlmod_records, cyclonedx, inventory, verify_release_files, verify_replayed_packages,
)
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


VALIDATE_SCHEMA = """
import json
import sys
from pathlib import Path
from jsonschema import Draft7Validator
from referencing import Registry, Resource

schema_dir, bom = map(Path, sys.argv[1:])
names = ('bom-1.6.schema.json', 'spdx.schema.json', 'jsf-0.82.schema.json')
schemas = [json.loads((schema_dir / name).read_text(encoding='utf-8')) for name in names]
registry = Registry().with_resources((item['$id'], Resource.from_contents(item)) for item in schemas)
Draft7Validator(schemas[0], registry=registry).validate(json.loads(bom.read_text(encoding='utf-8')))
print('CycloneDX 1.6 schema validation passed')
"""


def bazel_graph(args, workspace, selection, report, *, lock_mode):
    wrapper = [
        sys.executable, "-B", ROOT / "scripts/bazel.py", "--offline",
        "--workspace", workspace, "--configuration", selection,
        "--conan-dir", workspace / "build/conan", "--output-user-root", args.bazel_root, "--",
    ]
    module_graph = run_logged(
        [*wrapper, "mod", "graph", "--output=json", f"--lockfile_mode={lock_mode}"], report / "bazel-graph.log",
    )
    graph = json.loads(module_graph.stdout)
    if lock_mode == "update":
        imported = run_logged([*wrapper, "query", "--lockfile_mode=update", "@almond-qual-release//:*"],
                              report / "bazel-import.log")
        if "almond-qual-release-api" not in imported.stdout:
            raise SetupError("Bzlmod did not expose the Conan release API component.")
    lock = workspace / "MODULE.bazel.lock"
    records, edges = bzlmod_records(graph, read_json(lock))
    write_json(report / "bazel-graph.json", graph)
    return records, edges, lock


def conan_metadata(graph, conan):
    nodes = graph["graph"]["nodes"]
    origins, edges = {}, {}
    for package in packages(graph):
        if package["context"] != "host":
            continue
        reference = package["ref"].split("#", 1)[0]
        recipe = package_path(conan, package["ref"])
        origins[reference] = {
            "recipe_repository": package.get("url"),
            "homepage": package.get("homepage"),
            "license": package.get("license"),
            "recipe_sha256": artifact_sha256(recipe / "conanfile.py"),
        }
        edges[reference] = sorted(
            nodes[child]["ref"].split("#", 1)[0]
            for child, edge in package["dependencies"].items()
            if nodes[child]["context"] == "host" and edge["direct"]
        )
    return origins, edges


def syft_files(tool, directory, output):
    env = {
        **os.environ, "SYFT_CHECK_FOR_APP_UPDATE": "false",
        "SYFT_FILE_METADATA_SELECTION": "all", "SYFT_FILE_METADATA_DIGESTS": "sha256",
    }
    run_logged([tool, "scan", f"dir:{directory}", "-o", f"syft-json={output}"], output.with_suffix(".log"), env=env)
    return {
        file["location"]["path"].replace("\\", "/").lstrip("/"): sha["value"]
        for file in read_json(output)["files"] for sha in file.get("digests", ())
        if sha["algorithm"].lower() == "sha256"
    }


def verify_inventory(tool, release, work):
    payload = work / "payload"
    payload.mkdir()
    for name in ("runtime", "licenses"):
        shutil.copytree(release / name, payload / name)
    expected = inventory(payload)
    baseline = syft_files(tool, payload, work / "syft-baseline.json")
    if baseline != expected:
        raise SetupError(f"Syft inventory differs from the payload hashes: {baseline.keys() ^ expected.keys()}.")
    altered = work / "payload-with-extra-file"
    shutil.copytree(payload, altered)
    extra = "runtime/unexpected-probe.txt"
    (altered / extra).write_text("qualification inventory diff\n", encoding="utf-8")
    after = syft_files(tool, altered, work / "syft-altered.json")
    added, removed = sorted(after.keys() - baseline.keys()), sorted(baseline.keys() - after.keys())
    changed = sorted(name for name in baseline.keys() & after.keys() if baseline[name] != after[name])
    if added != [extra] or removed or changed:
        raise SetupError(f"Unexpected Syft inventory diff: {added}, {removed}, {changed}.")
    write_json(work / "syft-diff.json", {"files": len(baseline), "added": added, "removed": removed,
                                      "changed": changed, "extra_sha256": after[extra]})


def verify_licenses(tool, release, origins, report):
    output = report / "scancode.json"
    system = Path(os.environ["SystemRoot"])
    env = {**os.environ, "PATH": os.pathsep.join(map(str, (system / "System32", system)))}
    run_logged([tool, "--license", "--copyright", "--processes", "1",
                "--json-pp", output, release / "licenses"], report / "scancode.log", env=env)
    licensed = read_json(output)
    matches = {}
    for dependency in (EIGEN, OPENBLAS):
        required = origins[dependency]["license"]
        marker = dependency.replace("/", "-")
        files = {
            file["path"]: expression for file in licensed["files"]
            if marker in PurePosixPath(file["path"]).parts
            and (expression := file.get("detected_license_expression_spdx"))
        }
        selected = {name: expr for name, expr in files.items() if required in re.findall(r"[\w.+-]+", expr)}
        if not selected:
            raise SetupError(f"ScanCode did not locate the declared {required} text for {dependency}: {files}.")
        matches[dependency] = {"declared_spdx": required, "detected_files": selected, "all_detections": files}
    write_json(report / "licenses.json", {"tool": licensed["headers"][0]["tool_version"], "packages": matches})


def manifest_options(args, windows, selected, recorded):
    profile, arguments = build_arguments(windows, selected, args.work / "replay-toolchain", args.ninja)
    options = [*arguments[len(profiles(profile)):], *provider_arguments(windows, "msvc", args.ninja), "--no-remote"]
    for option, value in recorded[OPENBLAS]["options"].items():
        options.extend(("-o:h", f"openblas/*:{option}={value}"))
    return list(map(str, options))


def replay(args, release):
    manifest = read_json(release / "manifest.json")
    verify_release_files(release, manifest["files"])
    workspace = args.work / "replay"
    workspace.mkdir()
    for name, text in manifest["profiles"].items():
        (workspace / name).write_text(text, encoding="utf-8")
    selection = workspace / "selection.json"
    write_json(selection, manifest["configuration"])
    consumer_dir = workspace / "consumer"
    shutil.copytree(FIXTURE / "consumer", consumer_dir)
    shutil.copyfile(release / "MODULE.bazel.lock", consumer_dir / "MODULE.bazel.lock")
    conan = Conan(workspace / "c")
    conan.run("cache", "restore", release / "packages.tgz", log=workspace / "restore.log")
    command = [*profiles(workspace), *manifest["conan_arguments"], "--lockfile", release / "conan.lock"]
    _, exact = resolved(conan, consumer_dir, command, workspace / "conan-graph.json", {RELEASE, EIGEN, OPENBLAS})
    verify_replayed_packages(manifest["packages"], exact)
    conan.run("install", consumer_dir, *command, "--build=never", "-of", consumer_dir,
              log=workspace / "install.log")
    record, edges, _ = bazel_graph(args, consumer_dir, selection, workspace, lock_mode="error")
    if (record, edges) != (manifest["bazel_modules"], manifest["bazel_edges"]):
        raise SetupError("The replayed Bzlmod graph differs from the release manifest.")
    tampered = {**manifest["packages"], RELEASE: {
        **manifest["packages"][RELEASE], "full_reference": manifest["packages"][RELEASE]["full_reference"] + "-wrong",
    }}
    try:
        verify_replayed_packages(tampered, exact)
    except SetupError:
        pass
    else:
        raise SetupError("The verifier accepted a changed binary revision.")
    write_json(workspace / "replay.json", {
        "configuration": manifest["configuration"]["key"],
        "binaries": [item["full_reference"] for item in exact.values()],
        "bazel_modules": len(record), "changed_revision_rejected": True,
    })


def generate(args):
    bundle = args.qualification.resolve()
    release = bundle / "release"
    recorded = read_json(release / "qualification.json")
    windows = discover_profile_environment(args, read_manifest(args.manifest))
    selected = configuration(windows, "msvc", 20, "release", "dynamic")
    if recorded["configuration"]["key"] != selected["key"]:
        raise SetupError("The selected release toolchain differs from the archived qualification toolchain.")

    raw = read_json(bundle / "consumer-graph.json")
    conan = Conan(bundle / "c")
    origins, conan_edges = conan_metadata(raw, conan)
    options = manifest_options(args, windows, selected, recorded["packages"])
    workspace = args.work / "bazel"
    shutil.copytree(FIXTURE / "consumer", workspace)
    conan.run("install", workspace, *profiles(release), *options, "--lockfile", release / "conan.lock",
              "--build=never", "-of", workspace, log=args.work / "bazel-conan.log")
    modules, bazel_edges, lock = bazel_graph(args, workspace, release / "selection.json", args.work,
                                            lock_mode="update")
    shutil.copyfile(lock, release / "MODULE.bazel.lock")
    write_json(release / "sbom.cdx.json", cyclonedx(RELEASE, recorded["packages"], conan_edges, modules,
                                               bazel_edges, origins, recorded["runtime"]["files"]))
    run_logged([args.schema_python, "-B", "-c", VALIDATE_SCHEMA, args.schema_dir, release / "sbom.cdx.json"],
               args.work / "schema.log")
    verify_inventory(args.syft, release, args.work)
    verify_licenses(args.scancode, release, origins, args.work)
    manifest = {
        "version": 1,
        "configuration": recorded["configuration"],
        "profiles": {name: (release / name).read_text(encoding="utf-8") for name in ("host.profile", "build.profile")},
        "conan_arguments": options,
        "packages": recorded["packages"],
        "package_origins": origins,
        "bazel_modules": modules,
        "bazel_edges": bazel_edges,
        "files": {name: digest for name, digest in inventory(release).items() if name != "manifest.json"},
    }
    write_json(release / "manifest.json", manifest)
    replay(args, release)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--bazel-root", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    report = actions.add_parser("generate")
    for option in ("qualification", "schema-python", "schema-dir", "syft", "scancode"):
        report.add_argument(f"--{option}", type=Path, required=True)
    report.add_argument("--ninja", type=Path)
    restore = actions.add_parser("replay")
    restore.add_argument("--release", type=Path, required=True)
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.bazel_root = args.bazel_root.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        if args.action == "generate":
            generate(args)
        else:
            replay(args, args.release.resolve())
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-release-reports: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
