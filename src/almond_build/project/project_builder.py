"""Pass prepared Conan metadata to the selected native builder."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

from almond_build.integrations.bazel_config import bazel_settings, check_conan_configuration
from almond_build.integrations.conan_graph import profiles, run_logged, write_json
from .managed_guard import SELECTION, verify_prepared
from .managed_model import resolve_model
from .project_dependencies import export_integration, option_arguments, project_conan, remote_arguments, sync_vendor
from .project_templates import bazel_repository
from almond_build.integrations.tools import DEFAULT_MANIFEST, bazel_command, discover_tools, prepare_tools, read_manifest
from almond_build.integrations.windows import SetupError
from almond_build.integrations.xmake_config import xmake_environment, xmake_executable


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
    if project.backend == "bazel" and not project.manifest:
        packages = {}
        for node in json.loads(result.stdout)["graph"]["nodes"].values():
            if node["recipe"] == "Consumer" or node["context"] != "host" or not node.get("package_folder"):
                continue
            _, repository = bazel_repository(node)
            build_file = metadata / repository / "BUILD.rules_cc.bazel"
            if build_file.is_file():
                packages[repository] = {"package_folder": node["package_folder"], "build_file": str(build_file)}
        write_json(metadata / "almond-bazel-packages.json", packages)
    if project.backend == "xmake":
        digest = prepared["configuration"]["key"].rsplit("-", 1)[-1]
        config_directory = project.root / "build/xmake" / digest
        config_directory.mkdir(parents=True, exist_ok=True)
        environment = {
            "XMAKE_CONFIGDIR": str(config_directory), "XMAKE_GLOBALDIR": str(project.root / "build/xmake-global"),
        }
        if project.manifest:
            environment["ALMOND_XMAKE_PATH"] = managed_xmake_executable(project, offline=offline)
        write_json(metadata / "almond-cli-xmake.json", environment)
    return metadata


def managed_xmake_executable(project, *, offline):
    entry = read_manifest(DEFAULT_MANIFEST)["tools"]["xmake"]
    tool = prepare_tools({"xmake": entry}, project.root / "build/tools", {}, offline=offline)["xmake"]
    if not tool["path"]:
        raise SetupError("\n".join(tool["diagnostics"]) + "\nRun almond env setup for the Xmake backend.")
    return tool["path"]


def managed_selection(project, prepared):
    requested = prepared["configuration"]["managed"]
    return resolve_model(project.manifest, requested["profile"], project.backend)


def native_target(project, prepared, identifier=None):
    if not project.manifest:
        return identifier
    identifier = identifier or project.manifest["package"]["main_target"]
    target = managed_selection(project, prepared)["targets"].get(identifier)
    if target is None:
        # Native labels and names can address targets from handwritten build rules.
        return identifier
    if project.backend == "bazel":
        return f"//{target['bazel_package']}:{target['name']}"
    return target["name"]


def dependency_metadata(project, prepared):
    output = install_output(project, prepared)
    marker = "almond-toolchain.json" if project.backend == "xmake" else "almond-bazel.json"
    directories = [path.parent for path in output.glob(f"**/{marker}")]
    if len(directories) != 1:
        raise SetupError(f"Expected a single {marker} in {output}. Run almond build configure.")
    if project.manifest:
        data = prepared["configuration"]["managed"]
        expected = {key: data[key] for key in ("profile", "backend", "options")}
        verify_prepared(project.root, directories[0] / SELECTION, expected)
    return directories[0]


def install_output(project, prepared):
    digest = prepared["configuration"]["key"].rsplit("-", 1)[-1]
    return project.root / "build/conan" / project.backend / digest


def xmake_run(project, metadata, operation, arguments=(), *, log=True):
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
                      metadata / f"xmake-{operation}.log" if log else None, cwd=project.root, env=environment)


def bazel_invocation(project, prepared, *, offline=False, prepare=False, output_root=None, tool_cache=None):
    cache = tool_cache or project.root / "build/tools"
    manifest = read_manifest(DEFAULT_MANIFEST)["tools"]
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
    command, flags, environment = bazel_invocation(project, prepared, offline=offline,
                                                   prepare=prepare_tools or bool(project.manifest),
                                                   output_root=output_root)
    packages = metadata / "almond-bazel-packages.json"
    if project.manifest:
        environment["ALMOND_MANAGED_SELECTION"] = str(metadata / SELECTION)
    elif packages.is_file():
        environment["ALMOND_BAZEL_PACKAGES"] = str(packages)
    if operation in {"clean", "query", "mod"}:
        flags = ["--repo_contents_cache="]
        if offline:
            flags.append("--repository_disable_download")
    return run_logged([*command, operation, f"--lockfile_mode={lock_mode}", *flags, *arguments],
                      metadata / f"bazel-{operation}.log", cwd=project.root, env=environment)


def bzlmod_run(project, *, mode, offline=False, tool_cache=None):
    prepared = project.prepare()
    command, _, env = bazel_invocation(project, prepared, offline=offline, prepare=True, tool_cache=tool_cache)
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
