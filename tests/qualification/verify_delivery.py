"""Audit, build, or consume the locked Windows qualification packages."""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from verify_windows import ROOT

from almond_build.integrations.conan_graph import (
    Conan, dependency_edges, graph_error, package_records, profiles, python_requires, read_json,
    run_logged, write_json,
)
from almond_build.integrations.windows import SetupError

FIXTURES = ROOT / "examples/qualification"
LOCK = FIXTURES / "consumer/conan.lock"
APPROVED = {"almond-qual-private/0.1": "private", "almond-qual-native/0.1": "native"}
BAZEL_TARGETS = ("//:consumer", "//:module_consumer")


def export_recipes(conan, logs):
    conan.run("export", ROOT / "conan/almond-build", "--no-remote", log=logs / "export-almond-build.log")
    for directory in APPROVED.values():
        conan.run("export", FIXTURES / directory, "--no-remote", log=logs / f"export-{directory}.log")


def configure_report(directory, profile_dir):
    directory.mkdir(parents=True, exist_ok=True)
    selection = read_json(profile_dir / "selection.json")
    for name in ("selection.json", "host.profile", "build.profile"):
        shutil.copyfile(profile_dir / name, directory / name)
    shutil.copyfile(LOCK, directory / "conan.lock")
    return selection["key"]


def store_graph(conan, source, arguments, output, configuration):
    graph = conan.graph(source, arguments, output)
    packages = package_records(graph)
    return {
        "configuration": configuration,
        "packages": packages,
        "dependency_edges": dependency_edges(graph),
        "python_requires": python_requires(graph),
        "missing": [row for row in packages if row["binary"] == "Missing" and row["package_id"]],
        "graph_error": graph_error(graph),
    }


def require_packaged(resolution):
    if resolution["graph_error"]:
        raise SetupError(f"Conan graph error: {resolution['graph_error']}")
    rows = resolution["packages"]
    if {row["reference"] for row in rows} != APPROVED.keys():
        raise SetupError(f"Unexpected fixture packages: {rows}")
    if any(row["binary"] != "Cache" or not row["full_reference"] for row in rows):
        raise SetupError(f"Expected complete cached binary references for {resolution['configuration']}: {rows}")


def package_identities(resolution):
    return (
        [{field: value for field, value in row.items()
          if field not in ("binary", "package_revision", "full_reference")}
         for row in resolution["packages"]],
        resolution["dependency_edges"],
        resolution["python_requires"],
    )


def probe(conan, work, arguments, configuration, allow_missing):
    report = work / "report"
    result = store_graph(conan, FIXTURES / "consumer", arguments, report / "graph.json", configuration)
    install = conan.run("install", FIXTURES / "consumer", *arguments, "--build=never",
                        "-of", work / "install", log=report / "install.log", check=False)
    result["install_exit"] = install.returncode
    if result["graph_error"]:
        result["status"] = "graph-error"
    elif install.returncode and result["missing"] and all(
        f"Missing binary: {row['reference']}:{row['package_id']}" in install.stderr for row in result["missing"]
    ):
        result["status"] = "missing-binary"
    elif install.returncode or result["missing"]:
        result["status"] = "install-error"
    else:
        result["status"] = "available"
    write_json(report / "availability.json", result)
    if result["status"] == "missing-binary":
        for row in result["missing"]:
            print(f"{configuration}: missing {row['reference']}#{row['recipe_revision']}:{row['package_id']}")
        if allow_missing:
            return
    if result["status"] != "available":
        raise SetupError(f"{configuration}: {result['status']}. See {report / 'availability.json'}.")
    require_packaged(result)


def build_approved(conan, work, arguments, configuration, audited):
    if (audited["status"] not in ("available", "missing-binary")
            or audited["configuration"] != configuration
            or {row["reference"] for row in audited["packages"]} != APPROVED.keys()
            or any(not row["package_id"] or row["binary"] not in ("Cache", "Missing")
                   for row in audited["packages"])):
        raise SetupError("The availability report does not approve this fixture graph and configuration.")

    report = work / "report"
    graph_file = report / "graph.json"
    current = store_graph(conan, FIXTURES / "consumer", arguments, graph_file, configuration)
    if current["graph_error"] or package_identities(current) != package_identities(audited):
        raise SetupError(f"The graph in the clean build cache differs from the audited graph. See {graph_file}.")
    for ref, directory in APPROVED.items():
        if any(row["reference"] == ref for row in current["missing"]):
            conan.run("create", FIXTURES / directory, *arguments, f"--build={ref}",
                      log=report / f"build-{directory}.log")
    result = store_graph(conan, FIXTURES / "consumer", arguments, graph_file, configuration)
    write_json(report / "binaries.json", result)
    require_packaged(result)
    if package_identities(result) != package_identities(audited):
        raise SetupError("Built binary IDs differ from the audited package IDs.")

    save_packages(conan, graph_file, result["python_requires"], report / "packages.tgz", log=report / "save.log")


def save_packages(conan, graph_file, recipe_references, archive, *, log=None):
    selected = json.loads(conan.run(
        "list", "--graph", graph_file, "--graph-binaries=Cache", "--format=json",
    ).stdout)
    for ref in recipe_references:
        recipes = json.loads(conan.run("list", ref, "--format=json").stdout)
        selected["Local Cache"].update(recipes["Local Cache"])
    package_list = archive.with_suffix(".json")
    write_json(package_list, selected)
    conan.run("cache", "save", "--list", package_list, "--file", archive,
              "--no-source", log=log or archive.with_suffix(".save.log"))


def executable(output, name="almond_qual_consumer.exe"):
    metadata = output / "build/conan"
    receipts = [*metadata.glob("almond-toolchain.json"), *metadata.glob("*/almond-toolchain.json")]
    if len(receipts) != 1:
        raise SetupError(f"Expected one Xmake configuration in {output}: {receipts}")
    prepared = read_json(receipts[0])
    exe = Path(prepared["builddir"]) / name
    if not exe.is_file():
        raise SetupError(f"Xmake consumer executable is missing: {exe}")
    return exe, receipts[0].parent


def packaged(conan, work, arguments, configuration, args):
    report = work / "report"
    if conan.editables():
        raise SetupError(f"Expected a consumer cache with no editable registrations: {conan.home}")
    xmake_source = work / "x"
    shutil.copytree(FIXTURES / "consumer", xmake_source, ignore=shutil.ignore_patterns(".xmake", "__pycache__"))
    bazel_source = work / "b"
    shutil.copytree(FIXTURES / "bazel-consumer", bazel_source, ignore=shutil.ignore_patterns("__pycache__"))
    for patch in (FIXTURES / "builtin-bazel").glob("rules_cc-*.patch"):
        shutil.copyfile(patch, bazel_source / patch.name)
    xmake = store_graph(conan, xmake_source, arguments, report / "xmake-graph.json", configuration)
    bazel = store_graph(conan, bazel_source, arguments, report / "bazel-graph.json", configuration)
    require_packaged(xmake)
    require_packaged(bazel)
    if xmake != bazel:
        raise SetupError("Xmake and Bazel consumers resolved different Conan graphs.")
    if args.binaries and xmake != read_json(args.binaries):
        raise SetupError("The restored Conan graph differs from the packaged binary report.")

    output = work / "xout"
    conan.run("build", xmake_source, *arguments, "--build=never", "-of", output,
              log=report / "xmake-build.log")
    exe, xmake_metadata = executable(output)
    run_logged([exe], report / "xmake-run.log", cwd=exe.parent, env=conan.env)
    conan.run("install", bazel_source, *arguments, "--build=never", "-of", bazel_source,
              log=report / "bazel-install.log")
    bazel_metadata = bazel_source / "build/conan"
    selection = args.profile_dir / "selection.json"
    bazel_root = args.bazel_root or work / "bo"
    command = [
        sys.executable, "-B", ROOT / "scripts/bazel.py", "--workspace", bazel_source,
        "--configuration", selection, "--conan-dir", bazel_metadata,
        "--output-user-root", bazel_root, *(["--offline"] if args.offline else []), "--",
    ]
    flags = ["--experimental_cpp_modules"]
    run_logged([*command, "build", "--lockfile_mode=update", *flags, *BAZEL_TARGETS],
               report / "bazel-build.log", env=conan.env)
    shutil.copyfile(bazel_source / "MODULE.bazel.lock", report / "MODULE.bazel.lock")
    for target in BAZEL_TARGETS:
        run_logged([*command, "run", "--lockfile_mode=error", *flags, target],
                   report / f"bazel-run-{target[3:]}.log", env=conan.env)

    solution_root = work / "sln"
    scripts = [sys.executable, "-B", ROOT / "scripts/solutions.py"]
    for name, source, metadata, extra in (
        ("xmake", xmake_source, xmake_metadata, []),
        ("bazel", bazel_source, bazel_metadata, [
            "--configuration", selection, "--output-user-root", bazel_root,
            *(item for target in BAZEL_TARGETS for item in ("--target", target)),
        ]),
    ):
        run_logged([*scripts, name, "--workspace", source, "--conan-dir", metadata,
                    "--output", solution_root, *extra], report / f"{name}-solution.log", env=conan.env)
        solutions = list((solution_root / name).rglob("*.sln"))
        if len(solutions) != 1:
            raise SetupError(f"Expected one Windows solution for {name}: {solutions}")
        if args.msbuild:
            run_logged([args.msbuild, solutions[0], "/nologo", "/m:1", "/t:Build", "/p:Platform=x64"],
                       report / f"{name}-msbuild.log", env=conan.env)
    write_json(report / "delivery.json", {
        **xmake, "editable_registrations": conan.editables(), "xmake": "pass", "bazel": "pass",
        "solutions": "built" if args.msbuild else "generated",
        "conan_lock": "conan.lock", "bzlmod_lock": "MODULE.bazel.lock",
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("probe", "build-approved", "packaged"))
    parser.add_argument("--work", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--profile-dir", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--probe", type=Path, help="Availability JSON authorizing the fixture build")
    parser.add_argument("--archive", type=Path, help="Restore the Conan delivery archive into a new cache")
    parser.add_argument("--binaries", type=Path, help="Compare against the exact binaries from the build job")
    parser.add_argument("--allow-missing", action="store_true", help="Permit the recipe-only negative probe")
    parser.add_argument("--bazel-root", type=Path, help="Use an existing Bazel output user root")
    parser.add_argument("--offline", action="store_true", help="Use installed or cached Bazel")
    parser.add_argument("--msbuild", type=Path, help="Also build each generated Windows solution")
    args = parser.parse_args()
    if args.stage == "build-approved" and (not args.probe or args.archive):
        parser.error("build-approved requires --probe and a fresh recipe-only cache.")
    if args.stage == "packaged" and not args.archive:
        parser.error("packaged requires --archive.")
    try:
        args.work.mkdir(parents=True, exist_ok=False)
        conan = Conan(args.work / "c", xmake_root=args.work / "xg")
        arguments = [*profiles(args.profile_dir), "--no-remote", "--lockfile", LOCK]
        configuration = configure_report(args.work / "report", args.profile_dir)
        if args.archive:
            conan.run("cache", "restore", args.archive.resolve(), log=args.work / "report/restore.log")
        else:
            export_recipes(conan, args.work / "report")
        if args.stage == "probe":
            probe(conan, args.work, arguments, configuration, args.allow_missing)
        elif args.stage == "build-approved":
            build_approved(conan, args.work, arguments, configuration, read_json(args.probe))
        else:
            packaged(conan, args.work, arguments, configuration, args)
    except (SetupError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"verify_delivery: {error}", file=sys.stderr)
        return 1
    print(args.work / "report")


if __name__ == "__main__":
    sys.exit(main())
