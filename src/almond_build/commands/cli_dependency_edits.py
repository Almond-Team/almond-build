"""Handle managed requirements and confirmations for lock changes."""

import re
import sys

import tomlkit

from .output import emit
from almond_build.project.lock_candidates import apply_candidate, create_candidate, managed_declarations
from almond_build.project.project_config import Project
from almond_build.project.project_dependencies import remote_arguments
from almond_build.integrations.windows import SetupError

NAME = re.compile(r"[a-z0-9][a-z0-9_+.-]*\Z")
REFERENCE = re.compile(r"[a-z0-9][a-z0-9_+.-]*/[^\r\n/]+(?:@[^\r\n/]+/[^\r\n/]+)?\Z")


def register(actions, lock_actions, resolution_arguments):
    for action in ("add", "remove", "update"):
        parser = actions.add_parser(action, help=f"{action.capitalize()} project dependency requirements",
            description=f"{action.capitalize()} project dependency requirements",
        )
        resolution_arguments(parser)
        parser.add_argument("--preview", action="store_true",
            help="Report the proposed dependency edits and retain a lock candidate for review",
        )
        parser.set_defaults(handler=edit_command)
        if action == "add":
            parser.add_argument("reference", help="Conan requirement such as name/1.0")
            binding_arguments(parser)
        else:
            parser.add_argument("name", nargs="?" if action == "update" else None,
                help="Package name. Omit for a bulk update",
            )
            if action == "update":
                parser.add_argument("--to", metavar="REFERENCE",
                    help="Replace the selected requirement with this Conan reference",
                )
        parser.add_argument("--context", choices=("host", "build"), default="host",
            help="Dependency graph context, host by default",
        )
    options = actions.add_parser("options", help="Inspect or change package options",
        description="Inspect or change package options",
    )
    option_actions = options.add_subparsers(dest="operation", required=True)
    option_actions.add_parser("show",
        help="Show the declared Conan package options",
        description="Show the declared Conan package options",
    )
    set_option = option_actions.add_parser("set",
        help="Change a declared Conan package option",
        description="Change a declared Conan package option",
    )
    set_option.add_argument("assignment", help="Package option assignment, such as name/*:option=value")
    set_option.add_argument("--preview", action="store_true",
        help="Report the proposed option change before applying it",
    )
    resolution_arguments(set_option)
    options.set_defaults(handler=options_command)
    apply = lock_actions.add_parser("apply", help="Apply a reviewed Conan lock candidate",
        description="Apply a reviewed Conan lock candidate",
    )
    apply.add_argument("identifier", help="ID of the candidate to apply to the working Conan lockfile")
    apply.set_defaults(handler=apply_command)


def name_of(reference):
    if not REFERENCE.fullmatch(reference):
        raise SetupError(f"Expected a Conan reference such as name/1.0, got {reference!r}.")
    return reference.split("/", 1)[0]


def binding_arguments(parser):
    parser.add_argument("--component", help="Conan component used by the target binding")
    parser.add_argument("--target", help="Managed target ID to bind to the requirement")
    parser.add_argument("--visibility", choices=("public", "private"),
        help="Expose the binding publicly or keep it private to the target",
    )


def add_requirement(declarations, context, reference, component=None, target=None, *, managed=False, visibility=None):
    name = name_of(reference)
    if context == "build" and (component or target or visibility):
        raise SetupError("Component and target bindings require a host dependency.")
    if component and component != name and "::" not in component:
        component = f"{name}::{component}"
    if component and component != name and not component.startswith(f"{name}::"):
        raise SetupError(f"Component {component!r} must belong to {name}.")
    if managed:
        return add_manifest_requirement(declarations, context, name, reference, component, target, visibility)
    if visibility:
        raise SetupError("--visibility requires a managed almond.toml.")
    row = {"reference": reference}
    if context == "host":
        row["component"] = component or name
        if target:
            row["target"] = target
    for existing in declarations[context]:
        if name_of(existing["reference"]) == name:
            if existing["reference"] != reference:
                raise SetupError(f"{name} already has a managed requirement. Use almond deps update {name} --to.")
            if context == "host":
                row["component"] = component or existing.get("component", name)
                if target is None and existing.get("target"):
                    row["target"] = existing["target"]
            if existing == row:
                return False
            existing.clear()
            existing.update(row)
            return True
    declarations[context].append(row)
    return True


def add_manifest_requirement(declarations, context, name, reference, component, target, visibility):
    if not target and (component or visibility):
        raise SetupError("Select --target for a component or visibility binding.")
    if context not in declarations:
        declarations[context] = (tomlkit.array() if isinstance(declarations, tomlkit.items.InlineTable)
                                 else tomlkit.aot())
    rows = declarations[context]
    existing = next((row for row in rows if name_of(row["reference"]) == name), None)
    if existing is None:
        rows.append({"reference": reference})
        existing = rows[-1]
        if not target:
            return True
    elif existing["reference"] != reference:
        raise SetupError(f"{name} already has a managed requirement. Use almond deps update {name} --to.")
    if not target:
        return False
    component = component.split("::")[-1] if component and component != name else None
    if "bindings" not in existing:
        existing["bindings"] = tomlkit.array()
    bindings = existing["bindings"]
    for binding in bindings:
        if binding["target"] == target and binding.get("component") == component:
            if visibility and visibility != binding.get("visibility", "private"):
                binding["visibility"] = visibility
                return True
            return False
    binding = {"target": target}
    if component:
        binding["component"] = component
    if visibility:
        binding["visibility"] = visibility
    bindings.append(binding)
    return True


def edit_command(args):
    project = Project.load(args.workspace)
    remote = remote_arguments(args.offline, args.remote, project=project)
    if args.action == "update" and not args.to:
        if args.name and not NAME.fullmatch(args.name):
            raise SetupError(f"Expected a package name, got {args.name!r}.")
        plan = create_candidate(project, remote, update=args.name or "*", clean=True)
        return present(project, plan, args.preview, confirm=True)

    declarations, manifest_edit = managed_declarations(project)
    if args.action == "add":
        if not add_requirement(declarations, args.context, args.reference, args.component, args.target,
                               managed=bool(manifest_edit), visibility=args.visibility):
            emit({"status": "unchanged"})
            return 0
    else:
        rows = declarations.get(args.context, [])
        found = [row for row in rows if name_of(row["reference"]) == args.name]
        if len(found) != 1:
            raise SetupError(f"No managed {args.context} requirement named {args.name!r}.")
        row = found[0]
        if args.action == "remove":
            rows.remove(row)
        else:
            if name_of(args.to) != args.name:
                raise SetupError("--to must specify the same package name.")
            row["reference"] = args.to
    plan = create_candidate(project, remote, declarations=declarations, manifest_edit=manifest_edit,
                            clean=args.action != "add")
    return present(project, plan, args.preview, confirm=args.action == "update")


def options_command(args):
    project = Project.load(args.workspace)
    declarations, manifest_edit = managed_declarations(project)
    if "options" not in declarations:
        declarations["options"] = (tomlkit.inline_table() if isinstance(declarations, tomlkit.items.InlineTable)
                                   else tomlkit.table()) if manifest_edit else {}
    options = declarations["options"]
    if args.operation == "show":
        emit(options)
        return 0
    key, equals, value = args.assignment.partition("=")
    if not equals or ":" not in key or not value:
        raise SetupError("Expected an option assignment such as library/*:shared=True.")
    options[key] = value
    plan = create_candidate(project, remote_arguments(args.offline, args.remote, project=project),
                            declarations=declarations,
                            manifest_edit=manifest_edit)
    return present(project, plan, args.preview, confirm=True)


def present(project, plan, preview, *, confirm):
    must_confirm = confirm or plan["changes_pins"]
    status = "candidate" if preview or must_confirm else "applied"
    if status == "applied":
        apply_candidate(project, plan["id"])
    emit({"id": plan["id"], "status": status, "profiles": plan["profiles"]})
    if preview or not must_confirm or not sys.stdin.isatty():
        return 0
    print("Apply this dependency change? [y/N] ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().strip().lower() in {"y", "yes"}:
        apply_candidate(project, plan["id"])
        print(f"Applied {plan['id']}.", file=sys.stderr)
    return 0


def apply_command(args):
    project = Project.load(args.workspace)
    apply_candidate(project, args.identifier)
    emit({"id": args.identifier, "status": "applied"})
