"""Prepare native projects and publish the configurations of an IDE solution."""

import hashlib
import json
import sys
import tempfile
import uuid
from argparse import Namespace
from pathlib import Path

from almond_build.integrations.conan_graph import run_logged
from almond_build.integrations.configuration import workspace_write_lock
from almond_build.integrations.windows import SetupError
from almond_build.project.ide_launch import LAUNCH_RECEIPT, launch_profile, launch_receipt
from almond_build.project.ide_profiles import check_labels, check_toolchain, profile_matrix, selected_targets
from almond_build.project.ide_projects import project_entries, project_xml, publish, read_projects, solution_text
from almond_build.project.project_builder import bazel_invocation, bazel_run, install_dependencies, xmake_run
from almond_build.project.project_launch import project_directory, resolve_launch
from almond_build.project.solutions import check_solution_export, export_marker


def launch_settings(project, profiles, args):
    if not args.launch:
        return None
    declaration = (project.manifest or {}).get("launch", {}).get(args.launch, {})
    name = next((profile.name for profile in profiles if declaration.get("target") in profile.runnable),
                project.default_profile)
    return resolve_launch(project, name, args.launch, manual=bool(args.working_dir or args.run_arg))


def native_bazel_targets(project, prepared, metadata, offline):
    result = bazel_run(project, prepared, metadata, "query", ('kind("cc_(binary|test|library)", //...)',),
                       offline=offline)
    return dict.fromkeys(result.stdout.split())


def prepare_fragment(project, profile, args, targets, launch, directory, staged):
    prepared = project.prepare(profile.name)
    key = prepared["configuration"]["key"]
    metadata = install_dependencies(project, prepared, offline=args.offline, build_missing=args.build_missing)
    arguments = [sys.executable, "-B", "-m", "almond_build.project.solutions", project.backend,
                 "--workspace", project.root, "--conan-dir", metadata, "--output", staged,
                 "--almond-profile", profile.name, "--almond-key", key]
    if project.manifest:
        arguments.append("--managed")
    if launch and launch.target in profile.runnable:
        arguments.extend(("--launch-target", profile.targets[launch.target], "--working-dir", launch.directory))
        arguments.extend(f"--run-arg={value}" for value in launch.arguments)
    elif not launch:
        if args.working_dir:
            arguments.extend(("--working-dir", args.working_dir))
        arguments.extend(f"--run-arg={value}" for value in args.run_arg)
    for path in args.dll_dir:
        arguments.extend(("--dll-dir", path))
    if project.backend == "xmake":
        xmake_run(project, metadata, "f")
    else:
        command, _, _ = bazel_invocation(project, prepared, offline=args.offline, prepare=bool(project.manifest))
        arguments.extend(("--configuration", prepared["profiles"]["selection"],
                          "--output-user-root", command[1].split("=", 1)[1]))
        if not project.manifest:
            profile.targets.update((key, key) for key in native_bazel_targets(project, prepared, metadata, args.offline))
        selected = [profile.targets[key] for key in (targets or profile.targets) if key in profile.targets]
        if not selected:
            return {}, None, None
        for key in selected:
            arguments.extend(("--target", key))
    log = directory / "logs" / f"{profile.name}.log"
    result = run_logged(arguments, log, cwd=project.root)
    solution = Path(result.stdout.strip().splitlines()[-1])
    fragments = read_projects(solution)
    if not project.manifest:
        profile.targets.update((key, key) for key in fragments)
    return (fragments, solution.parent / "xmake-profile.cmd" if project.backend == "xmake" else None,
            launch_profile(project, prepared) if launch and launch.target in profile.runnable else None)


def render_solution(project, profiles, targets, fragments, commands, launch, config, directory, *, preparations, dll_dirs):
    files, launchers, projects = {}, {}, {}
    for name, command in commands.items():
        launcher = directory / "profiles" / f"{name}.cmd"
        files[launcher] = command.read_text(encoding="utf-8")
        launchers[name] = launcher
    previous = project_entries(config.solution_file) if config.solution_file.exists() else {}
    ordered = sorted(targets, key=lambda key: (key != (launch.target if launch else project.name),
                                               not any(key in profile.runnable for profile in profiles)))
    for key in ordered:
        sources = [fragments.get(profile.name, {}).get(profile.targets.get(key)) for profile in profiles]
        guid = next((source.guid for source in sources if source), None)
        identity = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
        if key in previous:
            guid = previous[key][1]
        if not guid:
            guid = "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, f"almond-build/{project.backend}/{key}")).upper() + "}"
        filename = key.rsplit(":", 1)[-1]
        if not filename or any(char in filename for char in '/\\<>"|?*'):
            raise SetupError(f"Invalid IDE project name: {key!r}")
        path = directory / "projects" / identity / f"{filename}.vcxproj"
        projects[key] = (path, guid)
        files[path] = project_xml(guid, profiles, key, fragments, launchers)
    files[config.solution_file] = solution_text(config.solution_file, export_marker(config), profiles, projects)
    if launch:
        record = launch_receipt(project, config.solution_file, launch, profiles, preparations, dll_dirs)
        files[directory / LAUNCH_RECEIPT] = json.dumps(record, indent=2) + "\n"
    publish(config, directory, files)


def export_solution(project, args):
    profiles = profile_matrix(project)
    launch = launch_settings(project, profiles, args)
    targets = selected_targets(profiles, args.targets) if project.manifest else ()
    if launch and launch.target not in targets:
        raise SetupError(f"Launch {launch.name!r} target {launch.target} is excluded by --targets.")
    if args.working_dir:
        args.working_dir = (project.root / args.working_dir).resolve()
        if not args.working_dir.is_dir():
            raise SetupError(f"IDE working directory does not exist: {args.working_dir}")
    selection = (project.backend, sorted(set(args.targets)), args.launch)
    digest = hashlib.sha256(json.dumps(selection).encode()).hexdigest()[:12]
    variant = f"{project.backend}-{args.launch + '-' if args.launch else ''}{digest}"
    directory = (project.root / "build/rider" / project.backend / variant).resolve()
    if not directory.is_relative_to(project.root):
        raise SetupError(f"IDE output directory must stay inside the project: {directory}")
    destination = args.solution_dir or (project.manifest or {}).get("ide", {}).get("solution_dir")
    destination = project_directory(project, destination, "solution directory") if destination else directory
    if destination.exists() and not destination.is_dir():
        raise SetupError(f"Solution directory is not a directory: {destination}")
    config = Namespace(workspace=project.root, variant=variant,
                       solution_file=destination / f"{project.root.name}-{variant}.sln")
    check_solution_export(config)
    check_toolchain(project, profiles, offline=args.offline)
    check_labels(profiles)
    fragments, commands, preparations = {}, {}, {}
    directory.parent.mkdir(parents=True, exist_ok=True)
    with (workspace_write_lock(directory.parent / "prepare", timeout=300),
          tempfile.TemporaryDirectory(prefix="ide-", dir=directory.parent) as staged):
        for profile in profiles:
            if profile.unavailable:
                continue
            try:
                rows, command, preparation = prepare_fragment(project, profile, args, targets, launch, directory, Path(staged))
                if preparation is not None:
                    preparations[profile.name] = preparation
                fragments[profile.name] = rows
                if command:
                    commands[profile.name] = command
                missing = set(profile.targets.values()).difference(rows)
                if project.backend == "bazel" and project.manifest:
                    missing.intersection_update(profile.targets[key] for key in targets if key in profile.targets)
                if missing:
                    raise SetupError(f"Missing projects for {', '.join(sorted(missing))}.")
            except (SetupError, OSError, ValueError) as error:
                raise SetupError(f"IDE profile {profile.name}: {error}") from error
        if not project.manifest:
            targets = selected_targets(profiles, args.targets)
        render_solution(project, profiles, targets, fragments, commands, launch, config, directory,
                        preparations=preparations, dll_dirs=args.dll_dir)
    return config.solution_file, profiles, launch
