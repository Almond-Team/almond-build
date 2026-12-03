"""Pass prepared Conan metadata to the selected native builder."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

from .bazel_config import bazel_settings, check_conan_configuration
from .conan_graph import profiles, run_logged, write_json
from .project_dependencies import export_integration, option_arguments, project_conan, remote_arguments, sync_vendor
from .project_templates import bazel_repository
from .resources import resource_root
from .tools import bazel_command, discover_tools, prepare_tools, read_manifest
from .windows import SetupError
from .xmake_config import xmake_environment, xmake_executable


def install_dependencies(project, prepared, *, offline=False, build_missing=False, remote=None):
    profile_dir = Path(prepared["profiles"]["directory"])
    output = install_output(project, prepared)
    lock = project.root / "conan.lock"
    if not lock.is_file():
        raise SetupError(f"Missing {lock}. Run almond deps lock create.")
    conan = project_conan(project)
    export_integration(project)
    vendor = sync_vendor(project)
    editable = bool(conan.editables())
    builds = ["--build=missing"] if build_missing else [
        f"--build=missing:{reference.split('#', 1)[0]}" for reference in vendor
    ]
    if editable:
        builds.append("--build=editable")
    if not builds:
        builds.append("--build=never")
    result = conan.run("install", project.root, *profiles(profile_dir), *option_arguments(project.root),
                       *remote_arguments(offline, remote), "--lockfile", lock, *builds,
                       "-of", output, "--format=json", log=profile_dir / "conan-install.log")
    metadata = dependency_metadata(project, prepared)
    if project.backend == "bazel":
        packages = {}
        for node in json.loads(result.stdout)["graph"]["nodes"].values():
            if node["recipe"] == "Consumer" or node["context"] != "host" or not node.get("package_folder"):
                continue
            _, repository = bazel_repository(node)
            build_file = metadata / repository / "BUILD.rules_cc.bazel"
            if build_file.is_file():
                packages[repository] = {"package_folder": node["package_folder"], "build_file": str(build_file)}
        write_json(metadata / "almond-bazel-packages.json", packages)
    else:
        digest = prepared["configuration"]["key"].rsplit("-", 1)[-1]
        config_directory = project.root / "build/xmake" / digest
        config_directory.mkdir(parents=True, exist_ok=True)
        write_json(metadata / "almond-cli-xmake.json", {
            "XMAKE_CONFIGDIR": str(config_directory), "XMAKE_GLOBALDIR": str(project.root / "build/xmake-global"),
        })
    return metadata


def dependency_metadata(project, prepared):
    output = install_output(project, prepared)
    marker = "almond-toolchain.json" if project.backend == "xmake" else "almond-bazel.json"
    directories = [path.parent for path in output.glob(f"**/{marker}")]
    if len(directories) != 1:
        raise SetupError(f"Expected a single {marker} in {output}. Run almond build configure.")
    return directories[0]


def install_output(project, prepared):
    digest = prepared["configuration"]["key"].rsplit("-", 1)[-1]
    return project.root / "build/conan" / project.backend / digest


def xmake_run(project, metadata, operation, arguments=()):
    data, environment = xmake_environment(metadata)
    executable = xmake_executable(environment)
    if operation == "f":
        options = {
            "plat": data["platform"], "arch": data["arch"], "toolchain": data["toolchain"],
            "mode": data["mode"], "runtimes": data["crt"], "builddir": data["builddir"],
            "cc": data["driver"], "cxx": data["driver"], "ld": data["linker"],
            "vs_toolset": data["toolset"], "vs_sdkver": data["sdk"],
            "almond_conan_dir": metadata.as_posix(),
        }
        arguments = ("-y", *(f"--{name}={value}" for name, value in options.items()), *arguments)
    return run_logged([executable, operation, "-P", project.root, *arguments],
                      metadata / f"xmake-{operation}.log", cwd=project.root, env=environment)


def bazel_invocation(project, prepared, *, offline=False, prepare=False, output_root=None):
    cache = project.root / "build/tools"
    manifest = read_manifest(resource_root() / "config/windows-tools.json")["tools"]
    entries = {name: manifest[name] for name in ("bazelisk", "bazel")}
    if prepare:
        selected = prepare_tools(entries, cache, {}, offline=offline)
    else:
        selected = discover_tools(entries, cache, {})
    tool = bazel_command(selected, cache, entries["bazel"])
    if not tool:
        diagnostics = [message for row in selected.values() for message in row["diagnostics"]]
        raise SetupError("\n".join(diagnostics) + "\nRun almond env setup for the Bazel backend.")
    selected_configuration = prepared["configuration"]
    flags, native_env = bazel_settings(selected_configuration)
    flags.append("--repo_contents_cache=")
    if offline:
        flags.append("--repository_disable_download")
    digest = selected_configuration["key"].rsplit("-", 1)[-1]
    workspace_id = hashlib.sha256(os.path.normcase(str(project.root)).encode()).hexdigest()[:16]
    base = Path(os.environ.get("ALMOND_BAZEL_OUTPUT_ROOT", str(Path(tempfile.gettempdir()) / "almond-bazel")))
    output_root = (output_root or base / workspace_id / digest).resolve()
    if output_root.is_relative_to(project.root):
        raise SetupError(f"Bazel output root {output_root} must be outside the project.")
    command = [tool["path"], f"--output_user_root={output_root}"]
    environment = os.environ | tool["environment"] | native_env
    return command, flags, environment


def bazel_run(project, prepared, metadata, operation, arguments=(), *, offline=False,
              lock_mode="error", prepare_tools=False, output_root=None):
    check_conan_configuration(prepared["configuration"], metadata)
    command, flags, environment = bazel_invocation(project, prepared, offline=offline, prepare=prepare_tools,
                                                   output_root=output_root)
    packages = metadata / "almond-bazel-packages.json"
    if packages.is_file():
        environment["ALMOND_BAZEL_PACKAGES"] = str(packages)
    if operation in {"clean", "query", "mod"}:
        flags = ["--repo_contents_cache="]
        if offline:
            flags.append("--repository_disable_download")
    return run_logged([*command, operation, f"--lockfile_mode={lock_mode}", *flags, *arguments],
                      metadata / f"bazel-{operation}.log", cwd=project.root, env=environment)


def bzlmod_run(project, *, mode, offline=False):
    prepared = project.prepare()
    command, _, env = bazel_invocation(project, prepared, offline=offline, prepare=True)
    flags = ["--repository_disable_download"] if offline else []
    return run_logged([*command, "--batch", "mod", "deps", "--repo_contents_cache=", f"--lockfile_mode={mode}", *flags],
                      project.root / "build/conan/logs/bzlmod.log", cwd=project.root, env=env)


def ensure_bzlmod_lock(project, *, offline=False):
    if project.backend != "bazel":
        return
    lock = project.root / "MODULE.bazel.lock"
    bzlmod_run(project, mode="error" if lock.is_file() else "update", offline=offline)
    if not lock.is_file():
        raise SetupError(f"Bazel did not produce {lock}. Check build/conan/logs/bzlmod.log.")
