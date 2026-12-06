"""Render and publish the files owned by a managed project."""

import json
from pathlib import Path

from almond_build.integrations.configuration import MODES, workspace_write_lock, write_text
from almond_build.integrations.tools import DEFAULT_MANIFEST
from .managed_guard import (
    INVENTORY, MODEL, content, current_digest, digest, inventory, managed_path, manifest_matches, manifest_state,
    separate_launch_environment,
)
from .managed_model import load_model
from .managed_xmake import quoted
from .project_templates import render
from .tool_settings import read_local_settings
from almond_build.resources import package_version, resource_root
from almond_build.integrations.windows import SetupError


INTEGRATION_REFERENCE = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"
PLATFORMS = """
platform(
    name = "msvc",
    constraint_values = [
        "@platforms//cpu:x86_64",
        "@platforms//os:windows",
        "@rules_cc//cc/private/toolchain:msvc",
    ],
)

platform(
    name = "clang_cl",
    constraint_values = [
        "@platforms//cpu:x86_64",
        "@platforms//os:windows",
        "@rules_cc//cc/private/toolchain:clang-cl",
    ],
)
"""


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def bazel_files(model):
    resources = resource_root()
    manifest = json.loads(content(DEFAULT_MANIFEST))
    name = model["package"]["name"].replace("-", "_").replace(".", "_")
    module = render("MODULE.bazel", {"IDENTIFIER": name}).replace('version = "0.1.0",',
                                                                 f'version = {quoted(model["package"]["version"])},', 1)
    module = module.replace('include("//:almond-packages.MODULE.bazel")',
                            'almond_configure = use_repo_rule("//:almond-managed-repo.bzl", "almond_configure")\n'
                            'almond_configure(name = "almond_config")')
    for key, version in sorted(model["bazel"]["modules"].items()):
        if key in {"rules_cc", "platforms"}:
            raise SetupError(f"bazel.modules.{key} collides with the managed toolchain.")
        module += f"bazel_dep(name = {quoted(key)}, version = {quoted(version)})\n"
    files = {
        "MODULE.bazel": "# Generated from almond.toml by almond project generate.\n" + module,
        ".bazelversion": manifest["tools"]["bazel"]["version"] + "\n",
        ".bazelignore": "build\n",
        "almond-managed-repo.bzl": render("managed-bazel-repo.bzl", {}),
        "almond-managed-targets.bzl": render("managed-bazel-targets.bzl", {}),
    }
    patches = resources / "patches"
    if not patches.is_dir():
        patches = resources / "examples/qualification/builtin-bazel"
    for path in ("rules_cc-msvc-utf8.patch", "rules_cc-clang-cl-modules.patch"):
        files[path] = content(patches / path)

    packages = {"", *(target["bazel_package"] for target in model["targets"].values())}
    for package in sorted(packages):
        prefix = package + "/" if package else ""
        rules = [(key, rule) for key, rule in model["extensions"].items() if rule["backend"] == "bazel"
                 and any(model["targets"][target]["bazel_package"] == package for target in rule["targets"])]
        build = ['# Generated from almond.toml by almond project generate.',
                 'load("//:almond-managed-targets.bzl", "almond_targets")']
        mapping = {}
        for index, (key, rule) in enumerate(rules):
            alias = f"_extension_{index}"
            build.append(f'load({quoted(rule["label"])}, {alias} = {quoted(rule["symbol"])})')
            mapping[key] = alias
        references = ", ".join(f"{quoted(key)}: {alias}" for key, alias in mapping.items())
        build += ["", f'almond_targets({quoted(package)}, {{{references}}})', ""]
        files[prefix + "BUILD.bazel"] = "\n".join(build) + ("" if package else PLATFORMS)
    return files


def generated_files(root, model=None):
    model, _ = separate_launch_environment(load_model(root) if model is None else model)
    package = Path(__file__).parent
    integration = package.parent / "integrations"
    package_type = {
        "library": "library", "header-only": "header-library", "static": "static-library",
        "shared": "shared-library", "executable": "application", "test": "application",
    }[model["targets"][model["package"]["main_target"]]["kind"]]
    files = {
        MODEL: json_text(model),
        ".almond/managed_model.py": content(package / "managed_model.py"),
        ".almond/managed_guard.py": content(package / "managed_guard.py"),
        ".almond/tool_settings.py": content(package / "tool_settings.py"),
        ".almond/managed_packaging.py": content(package / "managed_packaging.py"),
        "conanfile.py": render("managed-conan.py", {
            "NAME": repr(model["package"]["name"]), "VERSION": repr(model["package"]["version"]),
            "INTEGRATION": repr(INTEGRATION_REFERENCE), "PACKAGE_TYPE": repr(package_type),
            "OPTIONS": repr({name: row["values"] for name, row in sorted(model["options"].items())}),
            "DEFAULT_OPTIONS": repr({name: row["default"] for name, row in sorted(model["options"].items())}),
            "LINK_FLAGS": repr({build_type: list(link) for build_type, _, link in MODES.values()}),
        }),
    }
    if "xmake" in model["project"]["backends"]:
        files.update({
            "xmake.lua": render("managed-xmake.lua", {
                "NAME": quoted(model["package"]["name"]),
                "VERSION": quoted(model["package"]["version"]),
                "OPTIONS": "\n".join(f"option({quoted(name)})\n    set_default(\"profile\")\noption_end()"
                                     for name in sorted(model["options"])),
            }),
            ".almond/managed_rule.lua": render("managed-xmake-rule.lua", {}),
            ".almond/managed_xmake.py": content(package / "managed_xmake.py"),
        })
    if "bazel" in model["project"]["backends"]:
        files.update(bazel_files(model))
        files[".almond/bazel_native.py"] = content(integration / "bazel_native.py")
        files[".almond/msvc_bazel_driver.py"] = content(integration / "msvc_bazel_driver.py")
    return files


def native_build_file(path):
    return path.is_file() or (path.is_symlink() and not path.is_dir())


def check_bazel_build_names(root, files):
    for name in files:
        path = Path(name)
        if path.name != "BUILD.bazel":
            continue
        native = path.with_name("BUILD")
        if native_build_file(root / native):
            raise SetupError(f"Generated file ownership conflict: {name} would shadow {native.as_posix()}."
                             " Keep the native package separate or move its rules before reviewing a migration.")


def plan_generation(root):
    read_local_settings(root)
    manifest = managed_path(root, "almond.toml")
    source = content(manifest)
    files = generated_files(root)
    check_bazel_build_names(root, files)
    recorded = inventory(root) or {"outputs": {}}
    existing = {name: current_digest(root, name) for name in files}
    unowned = [name for name, value in existing.items()
               if Path(name).name == "BUILD.bazel" and value is not None and name not in recorded["outputs"]]
    if unowned:
        # A complete set with no inventory can be repaired after the inventory is lost.
        recovered = not recorded["outputs"] and all(existing[name] == digest(value) for name, value in files.items())
        if not recovered:
            raise SetupError("Generated file ownership conflict: " + ", ".join(sorted(unowned)) +
                             ". Keep the native package separate or use project adopt --managed to review migration.")
    manifest_keys = manifest_state(source)
    if manifest_keys.keys() <= recorded.keys() and manifest_matches(manifest_keys, recorded):
        # Equivalent changes leave the published inventory intact.
        manifest_keys = {key: recorded[key] for key in manifest_keys}
    retired = sorted(recorded["outputs"].keys() - files.keys())
    state = {
        "schema": 1, "generator": package_version(), **manifest_keys,
        "outputs": {name: digest(value) for name, value in files.items()},
    }
    files[INVENTORY] = json_text(state)
    existing[INVENTORY] = current_digest(root, INVENTORY)
    changes = {name: value for name, value in files.items() if existing[name] != digest(value)}
    removals = [name for name in retired if current_digest(root, name) is not None]
    owned = recorded["outputs"]
    conflicts = []
    for name in [*changes, *removals]:
        existing = current_digest(root, name)
        if name != INVENTORY and existing is not None and existing != owned.get(name):
            conflicts.append(name)
    return changes, removals, conflicts, state, digest(source)


def generate(root, *, check=False, restore=False):
    root = Path(root).resolve()
    if check:
        return _generate(root, check=True, restore=False)
    # On a case-insensitive filesystem, a root BUILD can block the build/ lock directory.
    if native_build_file(root / "BUILD"):
        check_bazel_build_names(root, generated_files(root))
    with workspace_write_lock(root / "build/conan/review"):
        return _generate(root, check=False, restore=restore)


def _generate(root, *, check, restore):
    changes, removals, conflicts, state, source = plan_generation(root)
    affected = sorted([*changes, *removals])
    if check and affected:
        raise SetupError(f"Generated files differ: {', '.join(affected)}. Run almond project generate.")
    if conflicts:
        recorded = inventory(root) or {"outputs": {}}
        unowned = [name for name in conflicts if name not in recorded["outputs"]]
        if unowned or not restore:
            raise SetupError(f"Generated file ownership conflict: {', '.join(unowned or conflicts)}."
                             " Review the changes before replacing owned files with --restore-generated.")
    if not check and affected:
        # A concurrent edit of the input must never be published as a successful generation.
        if current_digest(root, "almond.toml") != source:
            raise SetupError("almond.toml changed during generation. Run almond project generate again.")
        for name, value in changes.items():
            if name != INVENTORY:
                write_text(managed_path(root, name), value)
        for name in removals:
            managed_path(root, name).unlink()
        write_text(managed_path(root, INVENTORY), json_text(state))
    return {"changed": affected, "outputs": sorted(state["outputs"])}
