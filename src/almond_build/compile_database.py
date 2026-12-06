"""Export compile databases for local Clang tooling."""

import json
from pathlib import Path

from almond_build.integrations.bazel_ide import compile_source
from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.project.managed_guard import SELECTION
from almond_build.project.project_builder import bazel_invocation, bazel_run, native_target, xmake_run
from almond_build.project.tool_settings import bazel_flags
from almond_build.integrations.windows import SetupError


def expanded_arguments(arguments, directory):
    for argument in arguments:
        if not argument.startswith("@"):
            yield argument
            continue
        response = directory / argument[1:].strip('"')
        if not response.is_file():
            raise SetupError(f"Bazel did not materialize {response}. Build with --materialize_param_files.")
        # Bazel's Windows C++ toolchains write one argument per line.
        flags = [line.strip('"') for line in response.read_text(encoding="utf-8-sig").splitlines() if line]
        yield from expanded_arguments(flags, directory)


def analysis_arguments(flags):
    remaining = iter(flags)
    for flag in remaining:
        if flag in ("/clang:-MD", "/clang:-MMD"):
            continue
        if flag == "/clang:-MF":
            next(remaining, None)
            continue
        yield flag


def bazel_compile_database(command, flags, workspace, target, output, env):
    output.mkdir(parents=True, exist_ok=True)
    execution_root = Path(run_logged(
        [*command, "info", *flags, "execution_root"],
        output / "execution-root.log", cwd=workspace, env=env,
    ).stdout.strip())
    result = run_logged(
        [*command, "aquery", *flags, "--output=jsonproto", f'mnemonic("CppCompile", {target})'],
        output / "aquery.log", cwd=workspace, env=env,
    )
    graph = json.loads(result.stdout)
    targets = {row["id"]: row["label"] for row in graph.get("targets", [])}
    entries = []
    environments = {}
    for action in graph.get("actions", []):
        if targets.get(action["targetId"]) != target:
            continue
        arguments = action["arguments"]
        expanded = list(expanded_arguments(arguments[1:], execution_root))
        source = compile_source(expanded, workspace, execution_root)
        if source is None:
            continue
        # Clang tooling leaves clang-cl's forwarded dependency-output flags intact.
        # Drop those writes while retaining the include, dialect, and module inputs.
        entries.append({
            "directory": str(execution_root), "file": str(source),
            "arguments": [arguments[0], *analysis_arguments(expanded)],
        })
        environments[source] = {
            variable["key"].upper(): variable["value"]
            for variable in action.get("environmentVariables", [])
        }
    if not entries:
        raise SetupError(f"Bazel did not expose compile actions for {target}.")
    path = output / "compile_commands.json"
    write_json(path, entries)
    return path, environments


def compilation_database(project, prepared, metadata, target=None, *, offline=False):
    directory = metadata / "compile-database"
    if project.backend == "xmake":
        xmake_run(project, metadata, "project", ("-k", "compile_commands", directory))
        return directory / "compile_commands.json"
    target = target or native_target(project, prepared) or f"//:{project.name}"
    bazel_run(project, prepared, metadata, "build", ("--materialize_param_files", target), offline=offline)
    command, flags, env = bazel_invocation(project, prepared, offline=offline)
    if project.manifest:
        env["ALMOND_MANAGED_SELECTION"] = str(metadata / SELECTION)
    else:
        env["ALMOND_BAZEL_PACKAGES"] = str(metadata / "almond-bazel-packages.json")
    flags = [*flags, *bazel_flags(project.tools, "aquery"), "--lockfile_mode=error"]
    database, _ = bazel_compile_database(command, flags, project.root, target, directory, env)
    return database
