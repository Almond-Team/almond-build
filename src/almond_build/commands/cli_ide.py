"""Export all declared build profiles as a Windows solution."""

import os
import shutil
import subprocess
from pathlib import Path

from .cli_build import print_build_result
from .output import emit
from almond_build.integrations.conan_graph import run_logged
from almond_build.integrations.windows import SetupError, visual_studio_installation
from almond_build.project.ide_export import export_solution
from almond_build.project.ide_launch import prepare_solution_launch
from almond_build.project.native_debug import debug_native
from almond_build.project.project_config import Project
from almond_build.project.visual_studio_selection import initialize_selection


def register(commands):
    description = "Generate a solution with the backend and all profiles declared in almond.toml."
    parser = commands.add_parser("ide", help="Generate, open, run, or debug a Rider or Visual Studio solution",
                                 description=f"{description} Run and debug its named target with a literal environment.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, summary in (("generate", "Generate the solution and print its path"),
                            ("open", "Generate the solution and open it in the chosen IDE")):
        command = actions.add_parser(action, help=summary, allow_abbrev=False, description=(
            f"{description} [project].default_profile is the initial configuration when opened with almond. "
            "Set [profiles.NAME].ide_name to change its label. "
            "Unsupported profiles are listed as unavailable. Projects for every active target are included by default. "
            f"{summary}."
        ), epilog=f"Example: almond ide {action} rider --targets app smoke")
        command.add_argument("ide", choices=("rider", "visual-studio"), help="IDE that will consume the solution")
        command.add_argument("--targets", nargs="+", default=[], metavar="TARGET",
                             help="Include these manifest target IDs, native Xmake names, or native Bazel labels")
        command.add_argument("--dll-dir", type=Path, action="append", default=[],
                             help="Prepend this directory to the debugger PATH. Repeat for more directories")
        command.add_argument("--working-dir", type=Path, help="Run and Debug directory, relative to the project root")
        command.add_argument("--run-arg", action="append", default=[], help="One Run and Debug argument. Repeat to add more")
        command.add_argument("--launch", help="Apply [launch.NAME] to its target in every profile where it is runnable")
        command.add_argument("--solution-dir", type=Path,
                             help="Export the .sln here, relative to the project root. Overrides [ide].solution_dir")
        command.add_argument("--offline", action="store_true", help="Prepare available profiles using local tools and packages")
        command.add_argument("--build-missing", action="store_true", help="Allow Conan to build missing dependency binaries")
        if action == "open":
            command.add_argument("--executable", type=Path, help="Use this IDE executable instead of looking it up")
    run = actions.add_parser("run", help="Run a generated solution's named target with its literal environment",
                             description="Build and run the named target of a prepared solution. The program receives "
                                         "the environment from almond.toml without IDE substitution.", allow_abbrev=False)
    launch_arguments(run)
    run.set_defaults(handler=ide_run)
    debug = actions.add_parser("debug", help="Start a named target and attach the chosen IDE's native debugger",
                               description="Build the named target of a prepared solution, start it with a literal "
                                           "environment, and attach the chosen IDE before the program runs.",
                               allow_abbrev=False)
    debug.add_argument("ide", choices=("rider", "visual-studio"), help="IDE that will attach to the launched program")
    debug.add_argument("--executable", type=Path, help="Use this IDE executable instead of looking it up")
    launch_arguments(debug)
    debug.set_defaults(handler=ide_debug)
    parser.set_defaults(handler=ide_command)


def launch_arguments(command):
    command.add_argument("--solution", required=True, type=Path, help="An .sln generated with --launch in this workspace")
    command.add_argument("--profile", help="Available profile ID. Defaults to [project].default_profile")
    command.add_argument("--offline", action="store_true", help="Use local tools and cached packages")
    command.add_argument("--build-missing", action="store_true", help="Allow Conan to build missing packages")


def ide_run(args):
    project = Project.load(args.workspace)
    _, directory, command, environment, log = prepare_solution_launch(
        project, args.solution, args.profile, offline=args.offline, build_missing=args.build_missing,
    )
    result = run_logged(command, log, cwd=directory, env=environment, check=False)
    return print_build_result(result, diagnostics=True)


def ide_debug(args):
    if os.name != "nt":
        raise SetupError("Native IDE debugging is available on Windows.")
    project = Project.load(args.workspace)
    solution, directory, command, environment, log = prepare_solution_launch(
        project, args.solution, args.profile, offline=args.offline, build_missing=args.build_missing,
    )
    executable = ide_executable(args.ide, solution, args.executable, vs_root=project.tools.select("toolchain.vs_root"))
    return debug_native(command, environment, directory, args.ide, executable, solution,
                        log.with_name(f"{log.stem}-debug.log"))


def ide_command(args):
    project = Project.load(args.workspace)
    solution, profiles, launch = export_solution(project, args)
    report = {"solution": solution, "backend": project.backend, "profile": project.default_profile,
              "default_profile": project.default_profile,
              "profiles": {profile.name: {"configuration": profile.label, "available": not profile.unavailable,
                                          "reason": profile.unavailable} for profile in profiles}}
    if launch:
        report.update(launch=launch.name, target=launch.target)
    emit(report)
    if args.action == "open":
        renamed = any(profile.label != profile.project_configuration for profile in profiles)
        launch_ide(args.ide, solution, args.executable, initial_configuration=profiles[0].label if renamed else None)


def ide_executable(ide, solution, executable=None, *, vs_root=None):
    if not executable:
        if ide == "visual-studio":
            try:
                installation, _ = visual_studio_installation(vs_root)
            except SetupError as error:
                raise SetupError(f"{error} Open the generated solution at {solution}.") from error
            executable = installation / "Common7/IDE/devenv.exe"
        else:
            path = shutil.which("rider64") or shutil.which("rider")
            executable = Path(path) if path else None
    if not executable or not executable.is_file():
        raise SetupError(f"Could not find {ide}. Open the generated solution at {solution}.")
    return executable.resolve()


def launch_ide(ide, solution, executable=None, *, initial_configuration=None):
    executable = ide_executable(ide, solution, executable)
    if initial_configuration and os.name == "nt" and ide == "visual-studio" and executable.name.lower() == "devenv.exe":
        initialize_selection(solution, executable, initial_configuration)
    subprocess.Popen([str(executable), str(solution)], cwd=solution.parent)
