"""Export all declared build profiles as a Windows solution."""

import os
import shutil
import subprocess
from pathlib import Path

from .output import emit
from almond_build.integrations.windows import SetupError, visual_studio_installation
from almond_build.project.ide_export import export_solution
from almond_build.project.project_config import Project
from almond_build.project.visual_studio_selection import initialize_selection


def register(commands):
    description = "Generate a solution with the backend and all profiles declared in almond.toml."
    parser = commands.add_parser("ide", help="Generate or open a Rider or Visual Studio solution",
                                 description=description)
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
    parser.set_defaults(handler=ide_command)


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


def launch_ide(ide, solution, executable=None, *, initial_configuration=None):
    if not executable:
        if ide == "visual-studio":
            try:
                installation, _ = visual_studio_installation(None)
            except SetupError as error:
                raise SetupError(f"{error} Open the generated solution at {solution}.") from error
            executable = installation / "Common7/IDE/devenv.exe"
        else:
            path = shutil.which("rider64") or shutil.which("rider")
            executable = Path(path) if path else None
    if not executable or not executable.is_file():
        raise SetupError(f"Could not find {ide}. Open the generated solution at {solution}.")
    executable = executable.resolve()
    if initial_configuration and os.name == "nt" and ide == "visual-studio" and executable.name.lower() == "devenv.exe":
        initialize_selection(solution, executable, initial_configuration)
    subprocess.Popen([str(executable), str(solution)], cwd=solution.parent)
