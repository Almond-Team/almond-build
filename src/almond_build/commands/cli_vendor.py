"""Use locally exported sources as pinned Conan packages."""

import json
from pathlib import Path

from .cli_dependency_edits import add_requirement, binding_arguments, name_of, present
from .output import emit
from almond_build.project.lock_candidates import create_candidate, managed_declarations
from almond_build.project.project_config import Project
from almond_build.project.project_dependencies import export_integration, export_recipe, project_conan, remote_arguments, sync_vendor, vendor_records
from almond_build.integrations.windows import SetupError


def register(actions, resolution_arguments):
    vendor = actions.add_parser("vendor", help="Manage pinned local Conan package sources",
        description="Manage pinned local Conan package sources",
    )
    methods = vendor.add_subparsers(dest="operation", required=True)
    methods.add_parser("list",
        help="List the vendored package declarations",
        description="List the vendored package declarations",
    )
    sync = methods.add_parser("sync",
        help="Synchronize declared vendored sources into the project cache",
        description="Synchronize declared vendored sources into the project cache",
    )
    sync.add_argument("name", nargs="?", help="Vendored package to synchronize, or all declarations when omitted")
    update = methods.add_parser("update",
        help="Update the pinned source of a vendored package",
        description="Update the pinned source of a vendored package",
    )
    update.add_argument("name", help="Name of the vendored package to update")
    update.add_argument("--from", type=Path, dest="source", help="Path to the replacement source tree")
    add = methods.add_parser("add",
        help="Register a local Conan package source",
        description="Register a local Conan package source",
    )
    add.add_argument("source", type=Path, help="Local directory with a Conan recipe")
    add.add_argument("--import", action="store_true", dest="import_tree",
        help="Copy the source tree into the workspace vendor directory",
    )
    binding_arguments(add)
    for parser in (add, update):
        resolution_arguments(parser)
        parser.add_argument("--preview", action="store_true",
            help="Show the proposed vendor and lock changes before applying them",
        )
    vendor.set_defaults(handler=vendor_command)


def inspect_source(project, source):
    recipe = source / "conanfile.py"
    if not recipe.is_file():
        raise SetupError(f"Vendor recipe not found: {recipe}")
    export_integration(project)
    conan = project_conan(project)
    log = project.root / "build/conan/logs/vendor"
    metadata = json.loads(conan.run("inspect", recipe, "--format=json", log=log / "inspect.log").stdout)
    if metadata.get("package_type") != "header-library" and not any(
        (source / entry).is_file() for entry in ("xmake.lua", "BUILD.bazel")
    ):
        raise SetupError(f"Compiled vendor recipes require xmake.lua or BUILD.bazel in {source}.")
    return export_recipe(conan, recipe, log / "export.log")


def vendor_command(args):
    project = Project.load(args.workspace)
    records = vendor_records(project.root)
    if args.operation == "list":
        emit(records)
        return 0
    if args.operation == "sync":
        export_integration(project)
        emit({"exported": sync_vendor(project, name=args.name)})
        return 0

    remote = remote_arguments(args.offline, args.remote, project=project)
    declarations, manifest_edit = managed_declarations(project)
    updating = args.operation == "update"
    if updating and args.name not in records:
        raise SetupError(f"Unknown vendor dependency {args.name!r}.")
    source = ((Path.cwd() / args.source) if args.source else
              (project.root / records[args.name]["path"])).resolve()
    if source == project.root or project.root.is_relative_to(source):
        raise SetupError(f"Choose a library directory separate from the project root: {source}")
    importing = getattr(args, "import_tree", False) or (updating and not source.is_relative_to(project.root))
    if not importing and not source.is_relative_to(project.root):
        raise SetupError("Use almond deps vendor add --import for a source outside the project.")
    reference = inspect_source(project, source)
    name = name_of(reference)
    if updating and name != args.name:
        raise SetupError(f"Expected {args.name}, but {source} exports {reference}.")
    if not updating and name in records:
        raise SetupError(f"{name} already has a vendor source. Run almond deps vendor update {name}.")
    old_graph = json.loads((project.root / "conan.lock").read_text(encoding="utf-8"))
    already_locked = any(
        pin.startswith(f"{name}/") for field in ("requires", "build_requires") for pin in old_graph.get(field, ())
    )
    existing = [row for row in declarations.get("host", []) if name_of(row["reference"]) == name]
    if existing:
        existing[0]["reference"] = reference
    if not updating or not existing:
        add_requirement(declarations, "host", reference, getattr(args, "component", None),
                        getattr(args, "target", None), managed=bool(manifest_edit),
                        visibility=getattr(args, "visibility", None))
    if importing:
        target = Path("vendor") / (f"{name}-{reference.rsplit('#', 1)[-1][:12]}" if updating else name)
        if (project.root / target).exists():
            raise SetupError(f"Vendor import target already exists: {project.root / target}")
        imports = {target.as_posix(): source}
        inputs = ()
    else:
        target = source.relative_to(project.root)
        imports = {}
        inputs = (target.as_posix(),)
    records[name] = {"path": target.as_posix(), "reference": reference}
    plan = create_candidate(project, remote, declarations=declarations,
                            manifest_edit=manifest_edit,
                            local_files={"almond-vendor.json": json.dumps(records, indent=2) + "\n"},
                            clean=updating, imports=imports, expected_inputs=inputs)
    return present(project, plan, args.preview, confirm=updating or already_locked)
