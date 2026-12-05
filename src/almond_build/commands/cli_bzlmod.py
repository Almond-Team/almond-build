"""Review the Bazel module lock independently of Conan package resolution."""

import shutil
import uuid
from dataclasses import replace

from .cli_dependency_edits import present
from .output import emit
from almond_build.integrations.conan_graph import read_json, write_json
from almond_build.project.lock_candidates import apply_candidate, build_directory, ignored_project_files, review_inputs, state
from almond_build.project.project_builder import bzlmod_run
from almond_build.project.project_config import Project
from almond_build.integrations.windows import SetupError


def register(actions):
    parser = actions.add_parser("bzlmod", help="Check or update the Bazel module lock",
        description="Check or update the Bazel module lock",
    )
    methods = parser.add_subparsers(dest="operation", required=True)
    for action in ("check", "update"):
        summary = {
            "check": "Verify that MODULE.bazel.lock matches the module graph",
            "update": "Produce a candidate Bazel module lock",
        }[action]
        command = methods.add_parser(action, help=summary, description=summary)
        command.add_argument("--offline", action="store_true",
            help="Use available local tools and cached dependencies",
        )
        command.add_argument("--preview", action="store_true", help="Preview the change to MODULE.bazel.lock")
    apply = methods.add_parser("apply",
        help="Apply a reviewed Bazel module lock candidate",
        description="Apply a reviewed Bazel module lock candidate",
    )
    apply.add_argument("identifier", help="Candidate ID printed by deps bzlmod update")
    parser.set_defaults(handler=bzlmod_command)


def bzlmod_command(args):
    project = Project.load(args.workspace)
    if "bazel" not in project.backends:
        raise SetupError("Bzlmod commands require a Bazel project.")
    project = project.for_backend("bazel")
    if args.operation == "apply":
        apply_candidate(project, args.identifier)
        emit({"id": args.identifier, "status": "applied"})
        return 0
    lock = project.root / "MODULE.bazel.lock"
    if args.operation == "check":
        if not lock.is_file():
            raise SetupError(f"Missing {lock}. Run almond deps bzlmod update.")
        bzlmod_run(project, mode="error", offline=args.offline)
        emit({"lock": lock, "status": "valid"})
        return 0
    identifier = uuid.uuid4().hex
    directory = build_directory(project) / identifier
    stage = directory / "workspace"
    baseline = state(project.root, review_inputs(project))
    shutil.copytree(project.root, stage, ignore=ignored_project_files(project.root))
    bzlmod_run(replace(project, root=stage), mode="update", offline=args.offline,
               tool_cache=project.root / "build/tools")
    updated = stage / lock.name
    before = read_json(lock).get("registryFileHashes", {}) if lock.is_file() else {}
    after = read_json(updated).get("registryFileHashes", {})
    record = {
        "id": identifier, "baseline": baseline, "changes": {lock.name: updated.read_text(encoding="utf-8")},
        "profiles": {"bzlmod": {"registry_changes": [
            {"url": url, "before": before.get(url), "after": after.get(url)}
            for url in sorted(before.keys() | after.keys()) if before.get(url) != after.get(url)
        ]}}, "changes_pins": True,
    }
    write_json(directory / "plan.json", record)
    return present(project, record, args.preview, confirm=True)
