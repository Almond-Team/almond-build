"""Package a Conan project and retain the evidence needed to reproduce a release."""

import ast
import json
import shutil
import zipfile
from pathlib import Path

from .output import emit
from almond_build.integrations.conan_graph import (
    Conan, dependency_edges, package_records, profiles, python_requires, read_json, run_logged, write_json,
)
from almond_build.project.project_builder import bazel_invocation, managed_xmake_executable
from almond_build.project.project_config import BACKENDS, Project
from almond_build.project.project_dependencies import export_integration, option_arguments, project_conan, remote_arguments, sync_vendor
from almond_build.project.tool_settings import bazel_flags, xmake_flags
from almond_build.release import bzlmod_records, cyclonedx, inventory, verify_release_files, verify_replayed_packages
from almond_build.integrations.tools import artifact_sha256
from almond_build.integrations.windows import SetupError


def register(commands):
    parser = commands.add_parser("package", help="Build and verify a reproducible Conan package",
        description="Build and verify a reproducible Conan package",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("create", "verify", "bundle", "sbom", "replay"):
        summary = {
            "create": "Build and create the declared Conan package",
            "verify": "Build and test a standalone consumer of the package",
            "bundle": "Bundle an installed Conan graph for transfer",
            "sbom": "Write an SBOM for the resolved Conan graph",
            "replay": "Restore and verify a consumer from the recorded package inputs",
        }[action]
        command = actions.add_parser(action, help=summary, description=summary)
        command.add_argument("--profile", help="Declared profile to use. Defaults to [project].default_profile")
        command.add_argument("--backend", choices=BACKENDS,
            help="Select a backend. Managed package creation uses [package].backend",
        )
        command.add_argument("--offline", action="store_true",
            help="Use available local tools and cached dependencies",
        )
        if action in {"verify", "replay"}:
            command.add_argument("--consumer", type=Path, required=True,
                help="Path to a standalone consumer project",
            )
        if action == "create":
            command.add_argument("--build-missing", action="store_true",
                help="Allow Conan to build missing dependency binaries",
            )
    cache = actions.add_parser("cache",
        help="Export or import Conan cache archives",
        description="Export or import Conan cache archives",
    )
    cache_actions = cache.add_subparsers(dest="operation", required=True)
    export = cache_actions.add_parser("export",
        help="Save selected Conan references to an archive",
        description="Save selected Conan references to an archive",
    )
    export.add_argument("archive", type=Path, help="Destination archive path")
    export.add_argument("--reference", default="*",
        help="Conan reference pattern to export, all references by default",
    )
    restore = cache_actions.add_parser("import",
        help="Restore packages from a Conan cache archive",
        description="Restore packages from a Conan cache archive",
    )
    restore.add_argument("archive", type=Path, help="Input archive path")
    parser.set_defaults(handler=package_command)


def package_command(args):
    project = Project.load(args.workspace, getattr(args, "backend", None))
    conan = project_conan(project)
    if args.action == "cache":
        if args.operation == "export":
            result = conan.run("cache", "save", args.reference, "--file", args.archive.resolve())
        else:
            result = conan.run("cache", "restore", args.archive.resolve())
        print(result.stdout.strip())
        return 0
    if project.manifest:
        backend = project.manifest["package"]["backend"]
        if args.action == "create" and args.backend and args.backend != backend:
            raise SetupError(f"Package creation uses the {backend} backend declared in almond.toml [package].")
        project = project.for_backend(args.backend or backend)
    prepared = project.prepare(args.profile)
    directory = project.root / "build/package" / prepared["configuration"]["key"]
    directory.mkdir(parents=True, exist_ok=True)
    selected = profiles(Path(prepared["profiles"]["directory"]))
    if args.action == "create":
        output = package_create(project, conan, prepared, selected, directory, args)
    elif args.action == "verify":
        output = package_verify(conan, args.consumer, selected, directory, args.offline)
    elif args.action == "bundle":
        output = package_bundle(project, conan, prepared, directory, args.offline)
    elif args.action == "sbom":
        output = package_sbom(project, conan, prepared, directory, args.offline)
    else:
        output = package_replay(args.consumer, selected, directory)
    emit(output)
    return 0


def package_create(project, conan, prepared, selected, directory, args):
    lock = project.root / "conan.lock"
    if not lock.is_file():
        raise SetupError(f"Missing {lock}. Run almond deps lock create.")
    if conan.editables():
        raise SetupError("Package creation requires a package-only Conan cache. Disable active editables.")
    recipe = project.root / "conanfile.py"
    if not recipe.is_file():
        raise SetupError(f"Package creation requires {recipe}.")
    methods = {node.name for node in ast.walk(ast.parse(recipe.read_text(encoding="utf-8-sig")))
               if isinstance(node, ast.FunctionDef)}
    if project.backend == "bazel" and "package" not in methods:
        raise SetupError("This Bazel recipe is a consumer recipe. Declare a package() method for Conan packaging.")
    export_integration(project)
    vendor = sync_vendor(project)
    reference = json.loads(conan.run("inspect", project.root, "--format=json").stdout)
    name = reference["name"]
    builds = ["--build=missing"] if args.build_missing else [
        f"--build={name}/*", *(f"--build=missing:{ref.split('#', 1)[0]}" for ref in vendor),
    ]
    if project.manifest:
        if project.backend == "xmake":
            executable = managed_xmake_executable(project, offline=args.offline)
            selected = [*selected, "-c:h", f"user.almond:xmake={executable}"]
            flags = {stage: xmake_flags(project.tools, stage) for stage in ("f", "build")}
            if any(flags.values()):
                selected.extend(("-c:h", f"user.almond:xmake_flags={json.dumps(flags)}"))
        else:
            command, _, environment = bazel_invocation(project, prepared, offline=args.offline, prepare=True)
            conan.env.update(environment, CONAN_HOME=str(conan.home), ALMOND_BAZEL_PATH=str(command[0]), PYTHONUTF8="1")
            flags = {stage: bazel_flags(project.tools, stage) for stage in ("build", "info", "cquery")}
            if any(flags.values()):
                selected.extend(("-c:h", f"user.almond:bazel_flags={json.dumps(flags)}"))
            if (root := project.tools.select("bazel.package_cache_root")) is not None:
                selected.extend(("-c:h", f"user.almond:bazel_package_cache_root={root}"))
            if args.offline:
                selected = [*selected, "-c:h", "user.almond:bazel_offline=True"]
    result = conan.run("create", project.root, *selected, *option_arguments(project.root),
                       *remote_arguments(args.offline), "--lockfile", lock, *builds, "--format=json",
                       log=directory / "create.log")
    graph = json.loads(result.stdout)
    rows = package_records(graph)
    reference = next((row["full_reference"] for row in rows
                      if row["context"] == "host" and row["reference"].split("/", 1)[0] == name), None)
    if not reference:
        raise SetupError(f"Conan did not return a packaged binary for {name}.")
    write_json(directory / "graph.json", graph)
    write_json(directory / "package.json", {"reference": reference, "packages": rows})
    return {"reference": reference, "directory": directory}


def package_verify(conan, consumer, selected, directory, offline):
    published = read_json(directory / "package.json")
    reference = published["reference"].split(":", 1)[0]
    conan.run("test", consumer.resolve(), reference, *selected, *remote_arguments(offline),
              "--build=never", log=directory / "verify.log")
    return {"tested": reference, "log": directory / "verify.log"}


def package_bundle(project, conan, prepared, directory, offline):
    record = read_json(directory / "package.json")
    graph = directory / "graph.json"
    release = directory / "release"
    release.mkdir(exist_ok=True)
    selected = json.loads(conan.run("list", "--graph", graph, "--format=json").stdout)
    for recipe in python_requires(read_json(graph)):
        listed = json.loads(conan.run("list", recipe, "--format=json").stdout)
        for location, data in listed.items():
            selected.setdefault(location, {}).update(data)
    package_list = directory / "package-list.json"
    write_json(package_list, selected)
    conan.run("cache", "save", "--list", package_list, "--file", release / "packages.tgz",
              log=directory / "archive.log")
    conan.run("lock", "add", "--requires", record["reference"].split(":", 1)[0],
              "--lockfile", project.root / "conan.lock", "--lockfile-out", release / "conan.lock",
              log=directory / "consumer-lock.log")
    bzlmod = project.root / "MODULE.bazel.lock"
    if bzlmod.is_file():
        shutil.copyfile(bzlmod, release / bzlmod.name)
    for name in ("host", "build", "selection"):
        source = Path(prepared["profiles"][name])
        shutil.copyfile(source, release / source.name)
    runtime = release / "runtime"
    runtime.mkdir(exist_ok=True)
    with zipfile.ZipFile(release / "symbols.zip", "w", compression=zipfile.ZIP_DEFLATED) as symbols:
        for row in record["packages"]:
            full = row["full_reference"]
            if not full or row["context"] != "host":
                continue
            package = Path(conan.run("cache", "path", full).stdout.strip())
            for file in package.rglob("*"):
                if file.suffix.lower() == ".dll":
                    dest = runtime / file.name
                    if dest.is_file() and artifact_sha256(file) != artifact_sha256(dest):
                        raise SetupError(f"Different DLLs would share the runtime name {file.name}.")
                    shutil.copyfile(file, dest)
                elif file.suffix.lower() == ".pdb":
                    prefix = row["reference"].split("/", 1)[0]
                    symbols.write(file, (Path(prefix) / file.relative_to(package)).as_posix())
    package_sbom(project, conan, prepared, directory, offline)
    shutil.copyfile(directory / "sbom.json", release / "sbom.json")
    contents = inventory(release)
    contents.pop("manifest.json", None)
    write_json(release / "manifest.json", {**record, "files": contents})
    return {"release": release, "reference": record["reference"]}


def package_sbom(project, conan, prepared, directory, offline):
    record = read_json(directory / "package.json")
    root = record["reference"].split("#", 1)[0]
    graph = read_json(directory / "graph.json")
    packages = {}
    origins = {}
    for row in record["packages"]:
        if not row["full_reference"]:
            continue
        reference = row["reference"]
        if reference in packages and packages[reference]["full_reference"] != row["full_reference"]:
            raise SetupError(f"Multiple binary contexts for {reference} need distinct SBOM entries.")
        packages[reference] = row
        revision = row["full_reference"].split(":", 1)[0]
        recipe = Path(conan.run("cache", "path", revision).stdout.strip()) / "conanfile.py"
        node = next(node for node in graph["graph"]["nodes"].values()
                    if (node.get("ref") or "").split("#", 1)[0] == reference)
        origins[reference] = {"recipe_sha256": artifact_sha256(recipe), "license": node.get("license"),
                              "recipe_repository": node.get("url")}
    edges = {}
    for edge in dependency_edges(graph):
        source, target = edge["from"].split("#", 1)[0], edge["ref"].split("#", 1)[0]
        if source in packages and target in packages:
            edges.setdefault(source, set()).add(target)
    modules, module_edges = {}, {}
    if project.backend == "bazel":
        command, _, env = bazel_invocation(project, prepared, offline=offline)
        result = run_logged([*command, "mod", "graph", "--output=json", "--lockfile_mode=error"],
                            directory / "modules.log", cwd=project.root, env=env)
        modules, module_edges = bzlmod_records(json.loads(result.stdout), read_json(project.root / "MODULE.bazel.lock"))
    write_json(directory / "sbom.json", cyclonedx(root, packages, edges, modules, module_edges, origins,
                                                inventory(directory / "release/runtime")))
    return {"sbom": directory / "sbom.json"}


def package_replay(consumer, selected, directory):
    release = directory / "release"
    manifest = read_json(release / "manifest.json")
    verify_release_files(release, manifest["files"])
    conan = Conan(directory / "replay-cache")
    conan.run("cache", "restore", release / "packages.tgz", log=directory / "restore.log")
    result = conan.run("install", consumer.resolve(), *selected, "--no-remote", "--build=never",
                       "--lockfile", release / "conan.lock", "--format=json",
                       "-of", directory / "replay", log=directory / "replay.log")
    rows = package_records(json.loads(result.stdout))
    expected = {(row["context"], row["reference"]): row for row in manifest["packages"] if row["full_reference"]}
    actual = {(row["context"], row["reference"]): row for row in rows if row["full_reference"]}
    verify_replayed_packages(expected, actual)
    return {"reference": manifest["reference"], "verified": True}
