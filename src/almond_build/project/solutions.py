"""Export separate Windows solutions for the prepared Xmake and Bazel profiles."""

import argparse
import json
import os
import re
import subprocess
import sys
import uuid
import xml.etree.ElementTree as xml
from pathlib import Path

from almond_build.integrations.bazel_ide import HEADERS, MODULES, bazel_output, project_model, project_sources, uses_cpp_modules
from almond_build.integrations.configuration import write_text
from almond_build.project.managed_guard import SELECTION
from almond_build.project.project_launch import bazel_runfiles_environment
from almond_build.resources import resource_root
from almond_build.integrations.tools import DEFAULT_MANIFEST, PROJECT_ROOT
from almond_build.integrations.windows import SetupError
from almond_build.integrations.xmake_config import xmake_environment, xmake_executable

MSBUILD_NS = "http://schemas.microsoft.com/developer/msbuild/2003"
VC_PROJECT_TYPE = "{8BC9CEB8-8B4A-11D0-8D11-00A0C91BC942}"
INHERITED_PATH = "$([System.Environment]::GetEnvironmentVariable('PATH'))"
SOLUTION_PROJECT = re.compile(
    r'^Project\("[^"\n]+"\) = "(?P<name>[^"\n]+)", "(?P<file>[^"\n]+)"[^\n]*\n.*?^EndProject\s*?\n',
    re.MULTILINE | re.DOTALL,
)


def debugger_path(directories):
    return msbuild_list(str(directory.resolve()) for directory in directories)


def add_xmake_debugger_path(project, namespace, dll_path):
    for config in project.findall("m:PropertyGroup[@Label='XmakeConfig']", namespace):
        run_env = config.find("m:XmakeRunEnvs", namespace)
        if run_env is None:
            run_env = xml.SubElement(config, f"{{{MSBUILD_NS}}}XmakeRunEnvs")
        current = run_env.text or ""
        updated, replaced = re.subn(
            r"^PATH=", lambda match: f"{match[0]}{dll_path};", current, count=1, flags=re.IGNORECASE | re.MULTILINE,
        )
        run_env.text = updated if replaced else f"PATH={dll_path};{INHERITED_PATH}\n{current}".rstrip("\n")


def solution_profile(args, configuration):
    return args.almond_profile if args.managed else configuration["key"]


def solution_output(args, configuration):
    directory = args.output / args.backend / solution_profile(args, configuration)
    return directory / args.variant if args.variant else directory


def check_solution_export(args):
    path = args.solution_file
    if path is None:
        return
    if (not args.variant or path.suffix.lower() != ".sln" or path.is_symlink()
            or not path.parent.resolve().is_relative_to(args.workspace)):
        raise SetupError(f"Invalid solution export path: {path}")
    if not path.exists():
        return
    lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines() if path.is_file() else []
    if export_marker(args) not in lines:
        raise SetupError(f"A user file already exists at the solution export path: {path}")


def export_marker(args):
    return f"# Almond Build export: {args.variant}"


def publish_solution(args, source):
    if args.launch_target is None and args.solution_file is None:
        return source
    contents = source.read_text(encoding="utf-8-sig")
    if args.launch_target:
        projects = list(SOLUTION_PROJECT.finditer(contents))
        startup = next((item for item in projects if item["name"] == args.launch_target), None)
        if startup is None:
            raise SetupError(f"Launch target {args.launch_target} is missing from {source}.")
        begin = projects[0].start()
        contents = contents[:begin] + startup[0] + contents[begin:startup.start()] + contents[startup.end():]
    if args.solution_file is None:
        write_text(source, contents)
        return source

    destination = args.solution_file

    def rebase(project):
        relative = project["file"]
        if re.fullmatch(r"\{[0-9A-Fa-f-]+\}", relative):
            return project[0]
        if Path(relative).suffix.lower() not in {".vcxproj", ".csproj", ".fsproj", ".vbproj"}:
            return project[0]
        path = os.path.relpath(source.parent / relative, destination.parent)
        start, end = (offset - project.start() for offset in project.span("file"))
        return project[0][:start] + path + project[0][end:]

    contents = SOLUTION_PROJECT.sub(rebase, contents)
    lines = contents.splitlines(keepends=True)
    lines.insert(2, export_marker(args) + "\n")
    check_solution_export(args)
    write_text(destination, "".join(lines))
    return destination


def xmake_solution(args):
    prepared, environment = xmake_environment(args.conan_dir)
    executable = xmake_executable(environment)
    output = solution_output(args, prepared)
    subprocess.run(
        [executable, "project", "-k", "vsxmake", "-a", "x64", "-m", prepared["mode"], str(output)],
        cwd=args.workspace, env=environment, check=True,
    )
    solutions = list(output.rglob("*.sln"))
    if len(solutions) != 1:
        raise SetupError(f"Expected one generated solution at {output}, found {len(solutions)}.")
    solution = solutions[0]
    profile_command = solution.parent / "xmake-profile.cmd"
    conan_dir = args.conan_dir
    launcher = ide_action(args, "xmake", xmake_builddir=prepared["builddir"])
    legacy = [
        "@echo off", "setlocal",
        f'if not exist "{conan_dir / "almond-toolchain.json"}" goto missing',
        f'if not exist "{conan_dir / "almond-deps.json"}" goto missing',
        f'if not exist "{conan_dir / "conanbuild.bat"}" goto missing',
        f'call "{conan_dir / "conanbuild.bat"}"',
        "if errorlevel 1 exit /b %ERRORLEVEL%",
        f'"{executable}" %*', "exit /b %ERRORLEVEL%", ":missing",
        f'echo Missing Conan metadata for {prepared["key"]} at "{conan_dir}" 1>&2',
        "echo Run conan install with the corresponding host/build profiles. 1>&2",
        "exit /b 1", "",
    ]
    command = ["@echo off", subprocess.list2cmdline(launcher).replace("%", "%%") + " %*", "exit /b %ERRORLEVEL%", ""]
    write_text(profile_command, "\n".join(command if args.almond_profile else legacy))
    dll_path = debugger_path([*map(Path, prepared.get("runtime_dirs", [])), *args.dll_dir])
    for project in solution.parent.rglob("*.vcxproj"):
        # vsxmake generates the project and targets. Its tool launcher needs the Conan environment.
        tree = xml.parse(project)
        namespace = {"m": MSBUILD_NS}
        launcher = tree.find("m:PropertyGroup[@Label='XmakeProgram']", namespace)
        if launcher is None:
            raise SetupError(f"Missing vsxmake program properties in {project}.")
        for child in launcher.findall("m:XmakeProgramFile", namespace):
            launcher.remove(child)
        xml.SubElement(launcher, f"{{{MSBUILD_NS}}}XmakeProgramFile").text = str(profile_command)
        if args.managed:
            xml.SubElement(launcher, f"{{{MSBUILD_NS}}}XmakeCleanAll").text = "false"
        selected_launch = args.launch_target is None or project.stem == args.launch_target
        for paths in tree.findall("m:PropertyGroup[@Label='XmakePath']", namespace):
            target_directory = paths.find("m:XmakeTargetDir", namespace)
            run_directory = paths.find("m:XmakeRunDir", namespace)
            if target_directory is not None and not target_directory.text:
                target_directory.text = str(Path(prepared["builddir"]))
            if run_directory is not None:
                if selected_launch and args.working_dir is not None:
                    run_directory.text = str(args.working_dir)
                elif not run_directory.text:
                    run_directory.text = "$(XmakeTargetDir)"
        if selected_launch and (args.run_arg or args.launch_target):
            for arguments in tree.findall("m:PropertyGroup[@Label='XmakeConfig']/m:XmakeRunArgs", namespace):
                arguments.text = subprocess.list2cmdline(args.run_arg)
        if dll_path:
            add_xmake_debugger_path(tree, namespace, dll_path)
        xml.register_namespace("", MSBUILD_NS)
        write_text(project, xml.tostring(tree.getroot(), encoding="unicode") + "\n")
    return publish_solution(args, solution)


def guid(name):
    return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, "almond-build/bazel/" + name)).upper() + "}"


def props(parent, values, **attributes):
    group = xml.SubElement(parent, "PropertyGroup", attributes)
    for name, value in values.items():
        xml.SubElement(group, name).text = str(value)


def msbuild_list(values):
    escaped = str.maketrans({"%": "%25", "$": "%24", ";": "%3B"})
    return ";".join(value.translate(escaped) for value in values)


def ide_action(args, backend, *, xmake_builddir=None):
    command = [sys.executable, "-B", str(resource_root() / "scripts/ide_action.py"),
               "--workspace", str(args.workspace), "--profile", args.almond_profile or "",
               "--expected", args.almond_key or ""]
    if args.output_user_root is not None:
        command.extend(("--output-user-root", str(args.output_user_root)))
    if xmake_builddir is not None:
        command.extend(("--expected-xmake-builddir", str(xmake_builddir)))
    return [*command, backend]


def bazel_project(args, selection, name, project_id, target, artifact, command, model, build_flags, *, runnable):
    config_label = solution_profile(args, selection)
    condition = f"'$(Configuration)|$(Platform)'=='{config_label}|x64'"
    project = xml.Element("Project", DefaultTargets="Build", xmlns=MSBUILD_NS)
    configurations = xml.SubElement(project, "ItemGroup", Label="ProjectConfigurations")
    config = xml.SubElement(configurations, "ProjectConfiguration", Include=f"{config_label}|x64")
    xml.SubElement(config, "Configuration").text = config_label
    xml.SubElement(config, "Platform").text = "x64"
    props(project, {"ProjectGuid": project_id, "Keyword": "MakeFileProj", "RootNamespace": name}, Label="Globals")
    xml.SubElement(project, "Import", Project=r"$(VCTargetsPath)\Microsoft.Cpp.Default.props")
    configuration = {"ConfigurationType": "Makefile"}
    if selection["compiler"] == "clang-cl":
        configuration["PlatformToolset"] = "ClangCL"
    props(project, configuration, Label="Configuration")
    xml.SubElement(project, "Import", Project=r"$(VCTargetsPath)\Microsoft.Cpp.props")
    if args.almond_profile:
        launcher = ide_action(args, "bazel")
        build = [*launcher, "build", *build_flags, target]
        clean = [*launcher, "clean"]
        rebuild = [*launcher, "rebuild", *build_flags, *dict.fromkeys(args.target)] if args.managed else None
    else:
        build = [*command, "build", "--lockfile_mode=off", *build_flags, target]
        clean = [*command, "clean", "--lockfile_mode=off"]
        rebuild = None
    build = subprocess.list2cmdline([str(arg) for arg in build])
    clean = subprocess.list2cmdline([str(arg) for arg in clean])
    diagnostic = selection.get("diagnostic", {})
    values = {
        "NMakeBuildCommandLine": build,
        "NMakeReBuildCommandLine": (subprocess.list2cmdline(rebuild) if rebuild else clean + " && " + build),
        "NMakeCleanCommandLine": clean,
        "NMakeOutput": artifact,
        "NMakeIncludeSearchPath": msbuild_list(model.common.includes),
        "NMakePreprocessorDefinitions": msbuild_list(model.common.defines),
        "NMakeForcedIncludes": msbuild_list(model.common.forced_includes),
        "AdditionalOptions": " ".join([selection["compile_flags"][0], *diagnostic.get("compile_flags", [])]),
    }
    if model.modules:
        values["EnableCppModules"] = "true"
    if runnable:
        selected_launch = args.launch_target is None or args.launch_target == target
        directory = args.working_dir if selected_launch and args.working_dir else args.workspace
        values.update(LocalDebuggerCommand=artifact, LocalDebuggerWorkingDirectory=directory,
                      DebuggerFlavor="WindowsLocalDebugger")
        if selected_launch and args.run_arg:
            values["LocalDebuggerCommandArguments"] = subprocess.list2cmdline(args.run_arg)
        dll_path = debugger_path([*map(Path, diagnostic.get("runtime_dirs", [])), *model.runtime_dirs, *args.dll_dir])
        environment = []
        if args.managed:
            environment.extend(f"{key}={value}" for key, value in bazel_runfiles_environment(artifact).items())
        if dll_path:
            environment.append(f"PATH={dll_path};{INHERITED_PATH}")
        if environment:
            values["LocalDebuggerEnvironment"] = "\n".join(environment)
            values["LocalDebuggerMergeEnvironment"] = "true"
    props(project, values, Condition=condition)
    compile_defaults = xml.SubElement(
        xml.SubElement(project, "ItemDefinitionGroup", Condition=condition), "ClCompile",
    )
    xml.SubElement(compile_defaults, "LanguageStandard").text = f"stdcpp{selection['cppstd']}"
    xml.SubElement(compile_defaults, "AdditionalIncludeDirectories").text = "$(NMakeIncludeSearchPath)"
    if model.modules:
        xml.SubElement(compile_defaults, "ScanSourceForModuleDependencies").text = "true"

    items = xml.SubElement(project, "ItemGroup")
    for source in model.files:
        suffix = source.suffix.lower()
        kind = "ClInclude" if suffix in HEADERS else "ClCompile"
        item = xml.SubElement(items, kind, Include=str(source))
        if suffix in MODULES:
            xml.SubElement(item, "CompileAs").text = "CompileAsCppModule"
        context = model.compile.get(source, model.common)
        if context != model.common:
            xml.SubElement(item, "AdditionalIncludeDirectories").text = msbuild_list(context.includes)
            xml.SubElement(item, "PreprocessorDefinitions").text = msbuild_list(context.defines)
            xml.SubElement(item, "ForcedIncludeFiles").text = msbuild_list(context.forced_includes)
    for filename in ("BUILD.bazel", "MODULE.bazel"):
        xml.SubElement(items, "None", Include=str(args.workspace / filename))
    xml.SubElement(project, "Import", Project=r"$(VCTargetsPath)\Microsoft.Cpp.targets")
    xml.indent(project)
    return xml.tostring(project, encoding="unicode", xml_declaration=True) + "\n"


def bazel_solution(args):
    if not args.configuration or not args.target or not args.output_user_root:
        raise SetupError("Bazel export requires --configuration, --output-user-root and one or more --target labels.")
    selection = json.loads(args.configuration.read_text(encoding="utf-8"))
    label = solution_profile(args, selection)
    output = solution_output(args, selection)
    command = [
        sys.executable, "-B", resource_root() / "scripts/bazel.py", "--offline", "--workspace", args.workspace,
        "--configuration", args.configuration, "--conan-dir", args.conan_dir,
        "--output-user-root", args.output_user_root,
        "--manifest", DEFAULT_MANIFEST,
        "--cache-dir", args.workspace / "build/tools" if args.almond_profile else PROJECT_ROOT / "build/tools",
        *(["--require-lock"] if args.almond_profile else []), "--",
    ]
    targets = {}
    order = dict.fromkeys(args.target) if args.almond_profile else sorted(set(args.target))
    for target in order:
        match = re.fullmatch(r"//([A-Za-z0-9_./-]*):([A-Za-z0-9_.-]+)", target)
        if not match:
            raise SetupError(f"Expected a local Bazel C++ label, found {target!r}.")
        targets[target] = match.groups()
    declarations = {}
    if args.managed:
        prepared = json.loads((args.conan_dir / SELECTION).read_text(encoding="utf-8"))
        declarations = {f"//{target['bazel_package']}:{target['name']}": target["kind"]
                        for target in prepared["targets"].values()}
    shared = {target: target + ".dll" for target in targets if declarations.get(target) == "shared"}
    sources = project_sources(command, args.workspace, (*targets, *shared.values()))
    for target in targets:
        if target not in sources:
            raise SetupError(f"Bazel C++ rule not found: {target}.")
    modules = {target: uses_cpp_modules(command, target) for target in targets}
    # All projects share a Bazel server and need the same analysis options.
    build_flags = ("--experimental_cpp_modules",) if any(modules.values()) else ()
    bin_dir = Path(bazel_output(command, "info", "bazel-bin", *build_flags).strip())
    execution_root = Path(bazel_output(command, "info", "execution_root", *build_flags).strip())
    output_base = Path(bazel_output(command, "info", "output_base", *build_flags).strip())
    projects = []
    for target, (package, name) in targets.items():
        kind, files = sources[target]
        runnable = kind in {"cc_binary", "cc_test"}
        compile_owner = shared.get(target, target)
        if compile_owner != target:
            files |= sources[compile_owner][1]
        model = project_model(
            command, args.workspace, execution_root, output_base, target, files, modules[target], build_flags,
            compile_owner=compile_owner,
        )
        filename = (package.replace("/", ".") + "." if package else "") + name + ".vcxproj"
        project_id = guid(target)
        extension = ".exe" if runnable else ".dll" if target in shared else ".lib"
        artifact = bin_dir / package / (name + extension)
        write_text(output / filename, bazel_project(
            args, selection, name, project_id, target, artifact, command, model, build_flags, runnable=runnable,
        ))
        projects.append((target, filename, project_id))
    lines = [
        "Microsoft Visual Studio Solution File, Format Version 12.00",
        "# Visual Studio Version 18",
    ]
    for target, filename, project_id in projects:
        lines.extend([f'Project("{VC_PROJECT_TYPE}") = "{target}", "{filename}", "{project_id}"', "EndProject"])
    variant = f"{label}|x64"
    lines.extend(["Global", "\tGlobalSection(SolutionConfigurationPlatforms) = preSolution",
                  f"\t\t{variant} = {variant}", "\tEndGlobalSection",
                  "\tGlobalSection(ProjectConfigurationPlatforms) = postSolution"])
    for _, _, project_id in projects:
        lines.extend([f"\t\t{project_id}.{variant}.ActiveCfg = {variant}",
                      f"\t\t{project_id}.{variant}.Build.0 = {variant}"])
    lines.extend(["\tEndGlobalSection", "EndGlobal", ""])
    solution = output / "almond-bazel.sln"
    write_text(solution, "\n".join(lines))
    return publish_solution(args, solution)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", choices=("xmake", "bazel"))
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--conan-dir", required=True, type=Path)
    parser.add_argument("--configuration", type=Path)
    parser.add_argument("--output-user-root", type=Path)
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "build/rider")
    parser.add_argument("--target", action="append", default=[])
    parser.add_argument("--dll-dir", type=Path, action="append", default=[])
    parser.add_argument("--almond-profile", help="Use a CLI-managed profile in solution build commands")
    parser.add_argument("--almond-key", help="Exact configuration key expected by the solution")
    parser.add_argument("--managed", action="store_true")
    parser.add_argument("--working-dir", type=Path)
    parser.add_argument("--run-arg", action="append", default=[])
    parser.add_argument("--launch-target")
    parser.add_argument("--variant")
    parser.add_argument("--solution-file", type=Path)
    args = parser.parse_args()
    for field in ("workspace", "conan_dir", "configuration", "output_user_root", "output"):
        value = getattr(args, field)
        if value is not None:
            setattr(args, field, value.resolve())
    try:
        if args.variant and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.variant):
            raise SetupError(f"Invalid solution variant: {args.variant}")
        check_solution_export(args)
        print(xmake_solution(args) if args.backend == "xmake" else bazel_solution(args))
        return 0
    except (SetupError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"solutions: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
