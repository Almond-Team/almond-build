"""Export and open the current build profile as a Windows solution."""

import shutil
import subprocess
import sys
from pathlib import Path

from .cli_project import emit
from .conan_graph import run_logged
from .project_builder import bazel_invocation, bazel_run, install_dependencies, managed_selection, native_target, xmake_run
from .project_config import BACKENDS, Project
from .resources import resource_root
from .windows import SetupError


def register(commands):
    parser = commands.add_parser("ide", help="Generate or open a Rider or Visual Studio solution")
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("generate", "open"):
        command = actions.add_parser(action)
        command.add_argument("ide", choices=("rider", "visual-studio"))
        command.add_argument("--target", action="append", default=[])
        command.add_argument("--dll-dir", type=Path, action="append", default=[])
        command.add_argument("--working-dir", type=Path, help="Working directory for Run and Debug")
        command.add_argument("--run-arg", action="append", default=[], help="One argument for Run and Debug")
        command.add_argument("--profile")
        command.add_argument("--backend", choices=BACKENDS)
        command.add_argument("--offline", action="store_true")
        command.add_argument("--build-missing", action="store_true")
        if action == "open":
            command.add_argument("--executable", type=Path, help="Explicit IDE executable")
    parser.set_defaults(handler=ide_command)


def ide_command(args):
    project = Project.load(args.workspace, args.backend)
    name, _ = project.profile(args.profile)
    prepared = project.prepare(name)
    selection = prepared["configuration"]
    metadata = install_dependencies(project, prepared, offline=args.offline, build_missing=args.build_missing)
    script = resource_root() / "scripts/solutions.py"
    arguments = [sys.executable, "-B", script, project.backend, "--workspace", project.root,
                 "--conan-dir", metadata, "--output", project.root / "build/rider",
                 "--almond-profile", name, "--almond-key", selection["key"]]
    if project.manifest:
        arguments.append("--managed")
    if args.working_dir is not None:
        directory = (project.root / args.working_dir).resolve()
        if not directory.is_dir():
            raise SetupError(f"IDE working directory does not exist: {directory}")
        arguments.extend(("--working-dir", directory))
    for argument in args.run_arg:
        arguments.append(f"--run-arg={argument}")
    for directory in args.dll_dir:
        arguments.extend(("--dll-dir", directory))
    if project.backend == "xmake":
        xmake_run(project, metadata, "f")
    else:
        command, _, _ = bazel_invocation(project, prepared, offline=args.offline, prepare=bool(project.manifest))
        output = command[1].split("=", 1)[1]
        arguments.extend(("--configuration", prepared["profiles"]["selection"], "--output-user-root", output))
        rules = "binary|test|library" if project.kind == "library" else "binary|test"
        if project.manifest:
            declared = managed_selection(project, prepared)["targets"]
            ids = args.target or sorted(declared, key=lambda key: declared[key]["kind"] not in {"executable", "test"})
            targets = [native_target(project, prepared, key) for key in ids]
        else:
            targets = args.target or bazel_run(
                project, prepared, metadata, "query", (f'kind("cc_({rules})", //...)',), offline=args.offline,
            ).stdout.split()
        if not targets:
            raise SetupError("No supported Bazel C++ target was found. Select a target with --target.")
        if not args.target and not project.manifest:
            targets.sort(key=lambda target: (target != f"//:{project.name}", target))
        for target in targets:
            arguments.extend(("--target", target))
    result = run_logged(arguments, project.root / "build/rider/generate.log", cwd=project.root)
    solution = Path(result.stdout.strip().splitlines()[-1])
    if not solution.is_file():
        raise SetupError(f"The generator did not produce the reported solution: {solution}")
    emit({"solution": solution, "profile": name, "backend": project.backend})
    if args.action == "open":
        launch_ide(args.ide, solution, selection, args.executable)


def launch_ide(ide, solution, selection, executable=None):
    if not executable:
        if ide == "visual-studio":
            executable = Path(selection["linker_path"]).parents[7] / "Common7/IDE/devenv.exe"
        else:
            path = shutil.which("rider64") or shutil.which("rider")
            executable = Path(path) if path else None
    if not executable or not executable.is_file():
        raise SetupError(f"Could not find {ide}. Open the generated solution at {solution}.")
    subprocess.Popen([str(executable.resolve()), str(solution)], cwd=solution.parent)
