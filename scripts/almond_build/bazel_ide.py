"""Read the Bazel compilation context used by Windows IDE project files."""

import json
import subprocess
import xml.etree.ElementTree as xml
from dataclasses import dataclass
from pathlib import Path

from .windows import SetupError

HEADERS = {".h", ".hh", ".hpp", ".hxx", ".inl"}
MODULES = {".cppm", ".ixx", ".mpp", ".ccm", ".cxxm", ".c++m", ".mxx"}
SOURCES = {".c", ".cc", ".cpp", ".cxx"} | MODULES


def bazel_output(command, operation, *arguments):
    return subprocess.check_output(
        [*map(str, command), operation, "--lockfile_mode=off", *arguments],
        encoding="utf-8",
    )


def project_sources(command, workspace, targets):
    graph = xml.fromstring(bazel_output(command, "query", "--output=xml", f"set({' '.join(targets)})"))
    result = {}
    for rule in graph.findall("rule"):
        kind = rule.get("class")
        if kind not in {"cc_binary", "cc_test", "cc_library"}:
            continue
        files = set()
        for attribute in ("srcs", "hdrs", "module_interfaces"):
            for entry in rule.findall(f"list[@name='{attribute}']/label"):
                label = entry.get("value", "")
                package, separator, filename = label.removeprefix("//").partition(":")
                if not label.startswith("//") or not separator:
                    continue
                file = (workspace / package / filename).resolve()
                if file.is_relative_to(workspace) and file.suffix.lower() in HEADERS | SOURCES and file.is_file():
                    files.add(file)
        result[rule.get("name")] = kind, files
    return result


def flag_values(arguments, *switches):
    for index, argument in enumerate(arguments):
        for switch in switches:
            if argument == switch:
                if index + 1 < len(arguments):
                    yield arguments[index + 1]
                break
            if argument.startswith(switch):
                yield argument[len(switch):]
                break


def input_path(value, workspace, execution_root):
    path = Path(value)
    if not path.is_absolute():
        base = execution_root if path.parts and path.parts[0] in {"external", "bazel-out"} else workspace
        path = base / path
    return path.resolve()


def runfiles_directories(values, workspace, execution_root, output_base):
    directories = []
    for value in values:
        path = Path(value)
        if not path.is_absolute() and path.parts[0] == "external":
            directories.append((output_base / path).resolve().parent)
        else:
            directories.append(input_path(value, workspace, execution_root).parent)
    return tuple(dict.fromkeys(directories))


def compile_source(flags, workspace, execution_root):
    inputs = [
        input_path(item, workspace, execution_root) for item in flags
        if Path(item).suffix.lower() in SOURCES
        and (not item.startswith(("/", "-", "@")) or Path(item).is_absolute())
    ]
    return inputs[0] if len(inputs) == 1 else None


@dataclass(frozen=True)
class CompileContext:
    includes: tuple[str, ...]
    defines: tuple[str, ...]
    forced_includes: tuple[str, ...]


@dataclass(frozen=True)
class ProjectModel:
    files: tuple[Path, ...]
    compile: dict[Path, CompileContext]
    common: CompileContext
    modules: bool
    runtime_dirs: tuple[Path, ...]


def common_context(contexts):
    def common(values):
        return tuple(value for value in values[0] if all(value in other for other in values[1:])) if values else ()

    return CompileContext(*(
        common([getattr(context, field) for context in contexts])
        for field in ("includes", "defines", "forced_includes")
    ))


def uses_cpp_modules(command, target):
    return bool(bazel_output(
        command, "query", "--noimplicit_deps", "--notool_deps", "--output=label",
        f"labels(module_interfaces, deps({target}))",
    ).strip())


def project_model(command, workspace, execution_root, output_base, target, direct_files, modules, build_flags, *,
                  compile_owner=None):
    compile_owner = compile_owner or target
    graph = json.loads(bazel_output(
        command, "aquery", "--output=jsonproto", "--features=-compiler_param_file",
        *build_flags,
        f'mnemonic("CppCompile", deps({target}))',
    ))
    targets = {row["id"]: row["label"] for row in graph.get("targets", [])}
    compile_contexts = {}
    direct_contexts = []
    for action in graph.get("actions", []):
        owner = targets[action["targetId"]]
        flags = action["arguments"][1:]
        source = compile_source(flags, workspace, execution_root)
        if source is None:
            continue
        if owner != compile_owner and source.suffix.lower() not in MODULES:
            continue
        includes = list(flag_values(flags, "/external:I", "/I", "-I", "-isystem", "-iquote"))
        for variable in action.get("environmentVariables", []):
            if variable["key"].upper() == "INCLUDE":
                includes.extend(path for path in variable["value"].split(";") if path)
        context = CompileContext(
            tuple(dict.fromkeys(str(input_path(value, workspace, execution_root)) for value in includes)),
            tuple(dict.fromkeys(flag_values(flags, "/D", "-D"))),
            tuple(dict.fromkeys(str(input_path(value, workspace, execution_root))
                                for value in flag_values(flags, "/FI", "-include"))),
        )
        compile_contexts[source] = context
        if owner == compile_owner:
            direct_contexts.append(context)
    if any(file.suffix.lower() in SOURCES for file in direct_files) and not direct_contexts:
        raise SetupError(f"Bazel did not expose a C++ compile action for {target} in the selected profile.")
    runfiles = json.loads(bazel_output(
        command, "cquery", "--output=starlark", *build_flags, target,
        '--starlark:expr=json.encode([file.path for file in providers(target)["DefaultInfo"].default_runfiles.files.to_list() '
        'if file.extension.lower() == "dll"])',
    ))
    runtime_dirs = runfiles_directories(runfiles, workspace, execution_root, output_base)
    files = tuple(sorted(direct_files | compile_contexts.keys()))
    return ProjectModel(files, compile_contexts, common_context(direct_contexts), modules, runtime_dirs)
