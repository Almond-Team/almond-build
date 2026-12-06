"""Use Git submodules as workspace-local Conan editables."""

import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

from .cli_dependency_edits import add_requirement, binding_arguments, name_of, present
from .output import emit
from almond_build.integrations.conan_graph import read_json, run_logged, write_json
from almond_build.project.lock_candidates import create_candidate, managed_declarations
from almond_build.project.project_config import Project
from almond_build.project.project_dependencies import export_integration, export_recipe, project_conan, remote_arguments
from almond_build.integrations.windows import SetupError

MANIFEST = "almond-editables.json"


def register(actions, resolution_arguments):
    parser = actions.add_parser("editable", help="Manage Git submodules and workspace-local Conan registrations",
        description="Manage Git submodules and workspace-local Conan registrations",
    )
    methods = parser.add_subparsers(dest="operation", required=True)
    for action in ("sync", "enable", "disable", "status"):
        summary = {
            "sync": "Synchronize declared editable registrations with the workspace",
            "enable": "Enable editable Conan resolution for the selected submodules",
            "disable": "Disable editable Conan resolution",
            "status": "Show registered editable submodules",
        }[action]
        command = methods.add_parser(action, help=summary, description=summary)
        if action != "status":
            command.add_argument("name", nargs="?", help="Editable package name, or all declarations when omitted")
        command.add_argument("--offline", action="store_true",
            help="Use available local tools and cached dependencies",
        )
    add = methods.add_parser("add",
        help="Register a Git submodule as a Conan editable",
        description="Register a Git submodule as a Conan editable",
    )
    add.add_argument("url", help="Git repository URL for the submodule")
    add.add_argument("--conan-ref", required=True, help="Conan reference provided by the editable checkout")
    add.add_argument("--path", type=Path, help="Destination path for the submodule relative to the project")
    binding_arguments(add)
    resolution_arguments(add)
    update = methods.add_parser("update",
        help="Propose or apply a new Git revision of an editable submodule",
        description="Propose or apply a new Git revision of an editable submodule",
    )
    update.add_argument("name", help="Editable package name")
    update.add_argument("--commit", required=True, help="Git revision to check out")
    update.add_argument("--preview", action="store_true", help="Display the proposed change without applying it")
    resolution_arguments(update)
    parser.set_defaults(handler=editable_command)


def git(root, *arguments, check=True, offline=False):
    env = {**os.environ, "GIT_ALLOW_PROTOCOL": "file"} if offline else None
    return run_logged(["git", "-C", root, *arguments], log=None, env=env, check=check)


def mapping(project):
    file = project.root / MANIFEST
    return read_json(file) if file.is_file() else {}


def choose(entries, name):
    if not name:
        return entries
    selected = {ref: path for ref, path in entries.items() if ref == name or name_of(ref) == name}
    if len(selected) != 1:
        raise SetupError(f"No unique editable reference or name matching {name!r}.")
    return selected


def checkout_path(root, relative):
    path = (root / relative).resolve()
    if path == root or not path.is_relative_to(root):
        raise SetupError(f"Submodule path must be inside the project: {relative}")
    return path


def gitlink(root, relative):
    row = git(root, "ls-files", "--stage", "--", relative).stdout.partition("\t")[0].split()
    if len(row) != 3 or row[0] != "160000" or row[2] != "0":
        raise SetupError(f"Expected a Git submodule at {relative}.")
    return row[1]


def active_commit(root, path):
    if not path.is_dir():
        return None
    checkout = git(path, "rev-parse", "--show-toplevel", check=False)
    if checkout.returncode or Path(checkout.stdout.strip()).resolve() != path:
        return None
    return git(path, "rev-parse", "HEAD").stdout.strip()


def synchronize(project, entries, offline):
    for relative in entries.values():
        path = checkout_path(project.root, relative)
        pinned = gitlink(project.root, relative)
        actual = active_commit(project.root, path)
        if actual and actual != pinned and git(path, "status", "--porcelain").stdout.strip():
            raise SetupError(f"Submodule {relative} has local changes. Checkout {actual}, pinned {pinned}.")
        git(project.root, "submodule", "update", "--checkout", "--init", "--recursive", "--", relative,
            offline=offline)


def register_editables(project, operation, entries):
    if not entries:
        return
    if operation == "enable":
        export_integration(project)
    root = project.root
    runtime = root / "build/conan/editables"
    manifest = runtime / "selection.json"
    write_json(manifest, entries)
    run_logged([sys.executable, "-B", "-m", "almond_build.project.conan_workspace",
                operation, "--workspace", root, "--manifest", manifest],
               runtime / f"{operation}.log", cwd=root)


def editable_status(project):
    registered = project_conan(project).editables()
    rows = []
    for reference, relative in mapping(project).items():
        path = checkout_path(project.root, relative)
        rows.append({"reference": reference, "path": str(path), "pinned": gitlink(project.root, relative),
                     "head": active_commit(project.root, path), "registration": registered.get(reference)})
    return rows


def editable_command(args):
    project = Project.load(args.workspace)
    entries = mapping(project)
    if args.operation == "add":
        return editable_add(project, entries, args)
    if args.operation == "update":
        return editable_update(project, entries, args)
    if args.operation in {"sync", "enable", "disable"}:
        selected = choose(entries, args.name)
        if args.operation in {"sync", "enable"}:
            synchronize(project, selected, args.offline)
        if args.operation in {"enable", "disable"}:
            register_editables(project, args.operation, selected)
    emit(editable_status(project))
    return 0


def editable_add(project, entries, args):
    remote = remote_arguments(args.offline, args.remote, project=project)
    name = name_of(args.conan_ref)
    if "#" in args.conan_ref or args.conan_ref in entries:
        raise SetupError("Choose a new exact Conan reference without a recipe revision.")
    if Path(git(project.root, "rev-parse", "--show-toplevel").stdout.strip()).resolve() != project.root:
        raise SetupError("Editable submodules require the Git checkout root to match the Almond project root.")
    declarations, manifest_edit = managed_declarations(project)
    path = checkout_path(project.root, args.path or Path("vendor") / name)
    relative = path.relative_to(project.root).as_posix()
    if relative in entries.values():
        raise SetupError(f"Editable path already exists: {relative}")
    if path.exists():
        gitlink(project.root, relative)
        path_records = git(project.root, "config", "--file", ".gitmodules", "--get-regexp",
                           r"^submodule\..*\.path$", check=False).stdout.splitlines()
        names = [entry.partition(" ")[0].removesuffix(".path") for entry in path_records
                 if entry.partition(" ")[2] == relative]
        if len(names) != 1 or git(project.root, "config", "--file", ".gitmodules", "--get",
                                 f"{names[0]}.url").stdout.strip() != args.url:
            raise SetupError(f"Existing submodule {relative} does not match the requested URL.")
    else:
        git(project.root, "submodule", "add", "--", args.url, relative, offline=args.offline)
    synchronize(project, {args.conan_ref: relative}, args.offline)
    export_integration(project)
    exported = export_recipe(project_conan(project), path,
                             project.root / "build/conan/editables/export.log")
    if exported.split("#", 1)[0] != args.conan_ref:
        raise SetupError(f"Submodule {relative} exports {exported}, expected {args.conan_ref}.")
    direct = [row for row in declarations.get("host", []) if name_of(row["reference"]) == name]
    if not direct:
        add_requirement(declarations, "host", args.conan_ref, args.component, args.target,
                        managed=bool(manifest_edit), visibility=args.visibility)
    elif direct[0]["reference"].split("#", 1)[0] != args.conan_ref:
        raise SetupError(f"The project already requires {direct[0]['reference']}.")
    elif args.component or args.target or args.visibility:
        add_requirement(declarations, "host", direct[0]["reference"], args.component, args.target,
                        managed=bool(manifest_edit), visibility=args.visibility)
    entries[args.conan_ref] = relative
    plan = create_candidate(project, remote, declarations=declarations,
                            manifest_edit=manifest_edit,
                            local_files={MANIFEST: json.dumps(entries, indent=2) + "\n"},
                            expected_inputs=(relative,))
    result = present(project, plan, False, confirm=False)
    if args.conan_ref in mapping(project):
        register_editables(project, "enable", {args.conan_ref: relative})
    return result


def editable_update(project, entries, args):
    remote = remote_arguments(args.offline, args.remote, project=project)
    reference, relative = next(iter(choose(entries, args.name).items()))
    path = checkout_path(project.root, relative)
    old = gitlink(project.root, relative)
    if active_commit(project.root, path) != old or git(path, "status", "--porcelain").stdout.strip():
        raise SetupError(f"Update requires a clean checkout at pinned commit {old}: {path}")
    if not re.fullmatch(r"[a-fA-F0-9]{7,64}", args.commit):
        raise SetupError("--commit expects a Git commit SHA.")
    new = git(path, "rev-parse", "--verify", f"{args.commit}^{{commit}}", check=False)
    if new.returncode and not args.offline:
        git(path, "fetch", "origin", args.commit)
        new = git(path, "rev-parse", "--verify", f"{args.commit}^{{commit}}")
    if new.returncode:
        raise SetupError(f"Commit {args.commit} is unavailable in {path}.")
    commit = new.stdout.strip()
    if old == commit:
        emit({"status": "unchanged", "commit": old})
        return 0
    export_integration(project)
    conan = project_conan(project)
    registered = reference in conan.editables()
    log = project.root / "build/conan/editables"
    log.mkdir(parents=True, exist_ok=True)
    try:
        if registered:
            register_editables(project, "disable", {reference: relative})
        with tempfile.TemporaryDirectory(prefix="update-", dir=log) as temporary:
            work = Path(temporary)
            archive = work / "source.zip"
            git(path, "archive", "--format=zip", f"--output={archive}", commit)
            with zipfile.ZipFile(archive) as source:
                source.extractall(work / "source")
            source_reference = export_recipe(conan, work / "source", log / "update-export.log")
            if source_reference.split("#", 1)[0] != reference:
                raise SetupError(f"Commit changes Conan identity to {source_reference}. Add it as a new dependency.")
        name = name_of(reference)
        plan = create_candidate(project, remote, update=name, clean=True,
                                expected_inputs=(relative,),
                                git_change={"path": relative, "old": old, "new": commit})
        plan["profiles"]["git"] = {"path": relative, "before": old, "after": commit}
    finally:
        if registered:
            register_editables(project, "enable", {reference: relative})
    return present(project, plan, args.preview, confirm=True)
