"""Handle managed requirements and confirmations for lock changes."""

import re
import sys

from .cli_project import emit
from .lock_candidates import apply_candidate, create_candidate, managed_declarations
from .project_config import Project
from .project_dependencies import remote_arguments
from .windows import SetupError

NAME = re.compile(r"[a-z0-9][a-z0-9_+.-]*\Z")
REFERENCE = re.compile(r"[a-z0-9][a-z0-9_+.-]*/[^\r\n/]+(?:@[^\r\n/]+/[^\r\n/]+)?\Z")


def register(actions, lock_actions, resolution_arguments):
    for action in ("add", "remove", "update"):
        parser = actions.add_parser(action, help=f"{action.capitalize()} project dependency requirements")
        resolution_arguments(parser)
        parser.add_argument("--preview", action="store_true")
        parser.set_defaults(handler=edit_command)
        if action == "add":
            parser.add_argument("reference")
            parser.add_argument("--component")
            parser.add_argument("--target")
        else:
            parser.add_argument("name", nargs="?" if action == "update" else None)
            if action == "update":
                parser.add_argument("--to", metavar="REFERENCE")
        parser.add_argument("--context", choices=("host", "build"), default="host")
    options = actions.add_parser("options", help="Inspect or change package options")
    option_actions = options.add_subparsers(dest="operation", required=True)
    option_actions.add_parser("show")
    set_option = option_actions.add_parser("set")
    set_option.add_argument("assignment")
    set_option.add_argument("--preview", action="store_true")
    resolution_arguments(set_option)
    options.set_defaults(handler=options_command)
    apply = lock_actions.add_parser("apply", help="Apply a reviewed Conan lock candidate")
    apply.add_argument("identifier")
    apply.set_defaults(handler=apply_command)


def name_of(reference):
    if not REFERENCE.fullmatch(reference):
        raise SetupError(f"Expected a Conan reference such as name/1.0, got {reference!r}.")
    return reference.split("/", 1)[0]


def add_requirement(declarations, context, reference, component=None, target=None):
    name = name_of(reference)
    if context == "build" and (component or target):
        raise SetupError("Component and target bindings require a host dependency.")
    row = {"reference": reference}
    if context == "host":
        if component and component != name and "::" not in component:
            component = f"{name}::{component}"
        if component and component != name and not component.startswith(f"{name}::"):
            raise SetupError(f"Component {component!r} must belong to {name}.")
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


def edit_command(args):
    project = Project.load(args.workspace)
    remote = remote_arguments(args.offline, args.remote)
    if args.action == "update" and not args.to:
        if args.name and not NAME.fullmatch(args.name):
            raise SetupError(f"Expected a package name, got {args.name!r}.")
        plan = create_candidate(project, remote, update=args.name or "*", clean=True)
        return present(project, plan, args.preview, confirm=True)

    declarations = managed_declarations(project)
    if args.action == "add":
        if not add_requirement(declarations, args.context, args.reference, args.component, args.target):
            emit({"status": "unchanged"})
            return 0
    else:
        rows = declarations[args.context]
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
    plan = create_candidate(project, remote, declarations=declarations, clean=args.action != "add")
    return present(project, plan, args.preview, confirm=args.action == "update")


def options_command(args):
    project = Project.load(args.workspace)
    declarations = managed_declarations(project)
    options = declarations.setdefault("options", {})
    if args.operation == "show":
        emit(options)
        return 0
    key, equals, value = args.assignment.partition("=")
    if not equals or ":" not in key or not value:
        raise SetupError("Expected an option assignment such as library/*:shared=True.")
    options[key] = value
    plan = create_candidate(project, remote_arguments(args.offline, args.remote), declarations=declarations)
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
