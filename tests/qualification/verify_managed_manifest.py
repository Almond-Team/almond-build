"""Verify the managed Almond Math example in independent work directories."""

import argparse
import copy
import io
import json
import os
import runpy
import shlex
import shutil
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as xml
from collections import defaultdict
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from verify_windows import ROOT, native_commands
from support.locks import read_locks

from almond_build.integrations.bazel_config import bazel_settings
from almond_build.cli import main as almond_main
from almond_build.integrations.configuration import configuration, discover_profile_environment, write_profiles
from almond_build.project.ide_projects import read_projects
from almond_build.integrations.conan_graph import Conan, profiles, run_logged
from almond_build.project.managed_guard import INVENTORY, MODEL, verify_prepared
from almond_build.project.managed_model import load_model, parse_model, resolve_model
from almond_build.project.project_builder import xmake_run
from almond_build.project.project_config import Project
from almond_build.project.project_dependencies import create_lock, project_conan
from almond_build.project.project_features import add_ignores
from almond_build.project.project_launch import resolve_launch
from almond_build.integrations.tools import DEFAULT_MANIFEST, bazelisk_mapping, cached_tool, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


FIXTURE = ROOT / "examples/qualification/managed-almond-math"
REFERENCE = "almond-manifest-values/1.0"


def fixture_copy(work, name="math"):
    work = work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    project = work / name
    shutil.copytree(FIXTURE, project)
    return project


def create_provider(conan, project, arguments, log):
    result = conan.run("create", project / "provider", *arguments, "--no-remote", "--format=json", log=log)
    nodes = json.loads(result.stdout)["graph"]["nodes"].values()
    return next(Path(node["package_folder"]) for node in nodes if node.get("name") == REFERENCE.split("/")[0])


def almond(project, *arguments, check=True):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"}
    return run_logged([sys.executable, "-B", "-m", "almond_build.cli", "--workspace", project, *arguments],
                      None, cwd=project, env=env, check=check)


def verify_sources(args):
    project = fixture_copy(args.work)
    work = project.parent
    windows = discover_profile_environment(args, read_manifest(DEFAULT_MANIFEST))
    selected = configuration(windows, "msvc", 20, "debug", "dynamic")
    prepared = write_profiles(work / "profiles", selected, windows)
    package = create_provider(Conan(work / "conan"), project, profiles(Path(prepared["directory"])),
                              work / "provider.log")
    compiler, linker, environment = native_commands(windows, selected)
    include = [project / "include", project / "bindings/c/include",
               package / "include/constants", package / "include/scale"]
    compiler += [f"/I{path}" for path in include]

    def native(name, *command):
        return run_logged(command, work / f"{name}.log", cwd=work, env=environment).stdout

    def compile_source(name, source, *flags, c_source=False):
        command = compiler
        if c_source:
            command = [flag for flag in compiler if not flag.startswith(("/std:", "/EH"))]
            command.append("/TC")
        object_file = work / f"{name}.obj"
        native(f"compile-{name}", *command, *flags, f"/Fo{object_file}", project / source)
        return object_file

    math = compile_source("math", "src/math.cpp")
    ffi = compile_source("ffi", "bindings/c/src/ffi.cpp", "/DALMOND_FFI_BUILD")
    dll, import_library = work / "ffi.dll", work / "ffi.lib"
    native("link-ffi", *linker, "/DLL", f"/OUT:{dll}", f"/IMPLIB:{import_library}", math, ffi)
    for language, library, c_source in (("cpp", math, False), ("c", import_library, True)):
        probe = work / f"check-{language}.exe"
        obj = compile_source(f"check-{language}", f"consumers/check.{language}", c_source=c_source)
        native(f"link-{language}", *linker, f"/OUT:{probe}", obj, library)
        if native(f"run-{language}", probe).strip() != f"almond-math-{language}":
            raise SetupError(f"Unexpected result from {probe}.")
    print(f"Copied fixture, packaged both Conan components and ran the C++ and C consumers in {work}")


def verify_model(args):
    root = fixture_copy(args.work)
    model = load_model(root)
    default = resolve_model(model)
    if default["targets"]["math"]["kind"] != "static" or "ffi" in default["targets"]:
        raise SetupError("Default profile must expose a static library without FFI.")
    for backend in ("xmake", "bazel"):
        result = resolve_model(model, "release-shared-ffi", backend)
        if (result["configuration"]["backend"] != backend or result["configuration"]["cppstd"] != 23
                or result["targets"]["math"]["kind"] != "shared" or "ffi" not in result["components"]):
            raise SetupError(f"Shared FFI profile was not resolved for {backend}.")
    document = tomllib.loads((root / "almond.toml").read_text(encoding="utf-8"))
    for key, path, value, diagnostic in (
        ("unknown", ("project",), 1, "unknown fields"),
        ("options", ("targets", "ffi", "when"), {"nonexistent": True}, "when.options"),
        ("deps", ("targets", "core"), ["math"], "dependency cycle"),
        ("deps", ("targets", "math"), ["absent"], "targets.math.deps"),
        ("deps", ("targets", "math"), ["ffi"], "ffi is disabled"),
    ):
        data = copy.deepcopy(document)
        cursor = data
        for segment in path:
            cursor = cursor[segment]
        cursor[key] = value
        try:
            parse_model(root, data)
        except ValueError as error:
            if diagnostic not in str(error):
                raise
        else:
            raise SetupError(f"Invalid managed manifest was accepted: {path} {key}")
    verify_extension_forms(root, document)
    for schema in (1, 2):
        state = {**document, "schema": schema}
        configured = {**state, "xmake": {"link_jobs": 1}, "bazel": {"jobs": 2},
                      "conan": {"default_remote": "private"}, "quality": {"doxygen_config": "config.doxy"}}
        assert parse_model(root, configured) == parse_model(root, state)
    print(f"Verified the managed model, extension layouts and invalid-manifest diagnostics in {root}")


def verify_extension_forms(root, document):
    rows = {
        "lua-codegen": {"backend": "xmake", "path": "extensions/xmake_codegen.lua",
                        "symbol": "almond.math_codegen", "targets": ["math"]},
        "starlark-codegen": {"backend": "bazel", "path": "extensions/bazel_codegen.bzl",
                             "symbol": "math_codegen", "targets": ["math"],
                             "sources": ["//:generated_value.cpp"], "resources": ["//extensions:notes.txt"]},
        "package-notes": {"backend": "conan", "path": "extensions/package_assets.py",
                          "symbol": "install_notes", "targets": ["math"],
                          "when": {"profiles": ["release"]}},
    }

    def declare_nest(data, name):
        row = dict(data["extensions"].pop(name))
        backend = row.pop("backend")
        data.setdefault(backend, {}).setdefault("extensions", {})[name] = row

    for schema in (1, 2):
        flat = {**copy.deepcopy(document), "schema": schema, "extensions": copy.deepcopy(rows)}
        mixed = copy.deepcopy(flat)
        declare_nest(mixed, "starlark-codegen")
        declare_nest(mixed, "package-notes")
        assert parse_model(root, mixed) == parse_model(root, flat)
        declare_nest(mixed, "lua-codegen")
        model = parse_model(root, mixed)
        assert model == parse_model(root, flat)
        assert [model["extensions"][name]["stage"] for name in rows] == ["build", "declare", "package"]
        assert list(resolve_model(model, "debug", "xmake")["extensions"]) == ["lua-codegen"]
        assert list(resolve_model(model, "release", "bazel")["extensions"]) == [
            "package-notes", "starlark-codegen",
        ]

    duplicate = copy.deepcopy(mixed)
    duplicate["extensions"]["lua-codegen"] = rows["lua-codegen"]
    repeated_backend = copy.deepcopy(mixed)
    repeated_backend["xmake"]["extensions"]["lua-codegen"]["backend"] = "xmake"
    disabled = copy.deepcopy(mixed)
    disabled["project"]["backends"] = ["xmake"]
    bad_stage = copy.deepcopy(mixed)
    bad_stage["bazel"]["extensions"]["starlark-codegen"]["stage"] = "build"
    for data, fragments in (
        (duplicate, ("duplicate extension", "extensions.lua-codegen", "xmake.extensions.lua-codegen")),
        (repeated_backend, ("xmake.extensions.lua-codegen.backend", "containing table")),
        (disabled, ("bazel.extensions.starlark-codegen.backend", "got 'bazel'")),
        (bad_stage, ("bazel.extensions.starlark-codegen.stage", "got 'build'")),
    ):
        try:
            parse_model(root, data)
        except ValueError as error:
            if not all(fragment in str(error) for fragment in fragments):
                raise
        else:
            raise SetupError(f"Expected an invalid extension diagnostic containing {fragments}")


def verify_documentation(args):
    root = fixture_copy(args.work)
    documentation = (ROOT / "docs/guides/managed-project.md").read_text(encoding="utf-8")
    example = documentation.split("```toml\n", 1)[1].split("```", 1)[0]
    (root / "almond.toml").write_text(example, encoding="utf-8")
    model = load_model(root)
    for backend in ("xmake", "bazel"):
        selected = resolve_model(model, "release", backend)
        if selected["targets"]["hello"]["kind"] != "executable" or selected["configuration"]["cppstd"] != 23:
            raise SetupError(f"Documented manifest did not select the C++23 program for {backend}.")
    print(f"Verified the documented managed manifest in {root}")


def verify_profile_modes(args):
    root = fixture_copy(args.work / "managed")
    path = root / "almond.toml"
    original = path.read_text(encoding="utf-8")
    implicit = original.replace('[profiles.debug]\nmode = "debug"', "[profiles.debug]")
    implicit = implicit.replace('[profiles.release]\nmode = "release"', "[profiles.release]")
    implicit += "\n[profiles.release-debug-info]\n"

    def listed(project, name):
        return json.loads(almond(project, "project", "profile", "list").stdout)["profiles"][name]["mode"]

    path.write_text(implicit, encoding="utf-8")
    assert listed(root, "release") == "debug"
    native = args.work / "native"
    native.mkdir()
    (native / "almond.toml").write_text(
        '[project]\nname = "native"\nbackend = "xmake"\ndefault_profile = "release"\n[profiles.release]\n',
        encoding="utf-8",
    )
    assert listed(native, "release") == "debug"

    version_two = implicit.replace("schema = 1", "schema = 2", 1)
    explicit = version_two.replace("[profiles.release]\n", '[profiles.release]\nmode = "debug"\n', 1)
    path.write_text(explicit, encoding="utf-8")
    assert listed(root, "release") == "debug"
    path.write_text(version_two, encoding="utf-8")
    almond(root, "project", "generate")
    model = json.loads((root / MODEL).read_text(encoding="utf-8"))
    assert model["schema"] == 2
    for mode, build_type in (("debug", "Debug"), ("release", "Release"), ("release-debug-info", "RelWithDebInfo")):
        assert listed(root, mode) == model["profiles"][mode]["mode"] == mode
        for backend in ("xmake", "bazel"):
            prepared = json.loads(almond(root, "project", "profile", "show", mode,
                                         "--backend", backend, "--prepare").stdout)
            host = Path(prepared["profiles"]["host"]).read_text(encoding="utf-8")
            assert f"build_type={build_type}\n" in host

    inventoried = (root / INVENTORY).read_bytes()
    result = almond(root, "project", "profile", "add", "custom", check=False)
    assert result.returncode and "profiles.custom.mode" in result.stderr
    assert path.read_text(encoding="utf-8") == version_two
    path.write_text(version_two + "\n[profiles.custom]\n", encoding="utf-8")
    result = almond(root, "project", "generate", check=False)
    assert result.returncode and "profiles.custom.mode" in result.stderr
    assert (root / INVENTORY).read_bytes() == inventoried
    print(f"Verified schema-specific modes and prepared host profiles in {root}")


def verify_generation(args):
    left = fixture_copy(args.work / "first")
    right = fixture_copy(args.work / "second")
    for root in (left, right):
        (root / "conan.lock").write_text('{"lock": "sentinel"}', encoding="utf-8")
        (root / "user.lua").write_text("-- user file\n", encoding="utf-8")
        almond(root, "project", "generate")
    inventory = json.loads((left / INVENTORY).read_text(encoding="utf-8"))
    paths = [INVENTORY, *inventory["outputs"]]

    def snapshot(root, files=paths):
        return {name: (root / name).read_bytes() for name in files if (root / name).is_file()}

    def reject(root, path, *flags):
        previous = snapshot(root, [*paths, "almond.toml", "conan.lock", "user.lua"])
        result = almond(root, "project", "generate", *flags, check=False)
        if result.returncode == 0 or path not in result.stderr:
            raise SetupError(f"Expected a generated-file diagnostic mentioning {path}. {result.stderr}")
        if snapshot(root, previous) != previous:
            raise SetupError("A failed command changed a tracked input or generated output.")

    before = snapshot(left)
    if before != snapshot(right) or json.loads(almond(left, "project", "generate").stdout)["changed"]:
        raise SetupError("Generation depends on the checkout location or is not idempotent.")
    almond(left, "project", "generate", "--check")
    modified = ".almond/model.json"
    (left / modified).write_text("{}\n", encoding="utf-8")
    reject(left, modified, "--check")
    reject(left, modified)
    almond(left, "project", "generate", "--restore-generated")
    (left / modified).unlink()
    reject(left, modified, "--check")
    almond(left, "project", "generate")
    (left / INVENTORY).unlink()
    reject(left, INVENTORY, "--check")
    almond(left, "project", "generate")
    if snapshot(left) != before:
        raise SetupError("Recovery did not reconstruct the original generated files.")
    print(f"Verified generation, read-only drift diagnostics, and recovery in {args.work}")


def recipe_workspace(args):
    root = fixture_copy(args.work)
    work = root.parent
    windows = discover_profile_environment(args, read_manifest(DEFAULT_MANIFEST))
    conan = Conan(work / "conan")
    conan.run("export", ROOT / "conan/almond-build", "--no-remote", log=work / "integration.log")
    almond(root, "project", "generate")
    return root, conan, windows


def fixture_profiles(windows, work, mode="debug", cppstd=20):
    selected = configuration(windows, "msvc", cppstd, mode, "dynamic")
    prepared = write_profiles(work / "profiles", selected, windows)
    return profiles(Path(prepared["directory"]))


def install_profile(root, conan, windows, name, shared=False, ffi=False, *, backend="xmake"):
    work = root.parent
    arguments = fixture_profiles(windows, work, "debug" if name == "debug" else "release",
                                 20 if name == "debug" else 23)
    output = work / name
    result = conan.run("install", root, *arguments, "-c:h", f"user.almond:profile={name}",
                       "-c:h", f"user.almond:backend={backend}",
                       "-o:h", f"almond-math/*:shared={shared}", "-o:h", f"almond-math/*:ffi={ffi}",
                       "--no-remote", "-of", output, "--format=json", log=work / f"install-{name}.log")
    report, = output.rglob("almond-managed.json")
    return report, json.loads(result.stdout)["graph"]["nodes"]["0"]


def verify_recipe(args):
    root, conan, windows = recipe_workspace(args)
    work = root.parent
    arguments = fixture_profiles(windows, work)
    create_provider(conan, root, arguments, work / "provider.log")
    exported = conan.run("export", root, "--no-remote", "--format=json", log=work / "export.log")
    reference = json.loads(exported.stdout)["reference"]
    sources = Path(conan.run("cache", "path", reference, "--folder=export_source").stdout.strip())
    for path in ("src/math.cpp", "bindings/c/src/ffi.cpp", "bindings/c/include/almond_math_ffi.h",
                 "include/almond/core.hpp", "include/almond/math.hpp", "almond.toml", INVENTORY):
        if not (sources / path).is_file():
            raise SetupError(f"Conan did not export {path}.")
    expected = {"debug": ("static-library", False, False),
                "release-ffi": ("static-library", False, True),
                "release-shared-ffi": ("shared-library", True, True)}
    for name, (kind, shared, ffi) in expected.items():
        report, node = install_profile(root, conan, windows, name, shared, ffi)
        model = json.loads(report.read_text(encoding="utf-8"))
        if node["package_type"] != kind or ("ffi" in model["components"]) != ffi:
            raise SetupError(f"Unexpected Conan package contract for {name}: {node['package_type']}, {model['components']}.")
        components = json.loads(report.with_name("almond-deps.json").read_text(encoding="utf-8"))["components"]
        if set(components) != {f"{REFERENCE.split('/')[0]}::constants", f"{REFERENCE.split('/')[0]}::scale"}:
            raise SetupError(f"Conan did not preserve the provider components for {name}.")
        # Inspect the generated consumer contract before the native packaging phase.
        recipe = runpy.run_path(str(root / "conanfile.py"))["AlmondProject"]
        info = defaultdict(lambda: SimpleNamespace(set_property=lambda *_: None))
        recipe.package_info(SimpleNamespace(name="almond-math", selected=lambda **_: model,
                                            cpp_info=SimpleNamespace(components=info)))
        if (info["math"].includedirs != ["include"] or info["math"].libs != ["almond-math"]
                or bool(info["math"].bindirs) != shared or ("ffi" in info) != ffi
                or (ffi and info["ffi"].bindirs != ["bin"])):
            raise SetupError(f"Incorrect installation interface for {name}.")
    print(f"Verified exported Conan inputs, static/shared type, conditional FFI, and component metadata in {work}")


def verify_local_settings(args):
    root, conan, _ = recipe_workspace(args)
    work = root.parent
    manifest = root / "almond.toml"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace(
        "[targets.math]\n", '[targets.math]\nresources = ["*.toml"]\n', 1), encoding="utf-8")
    almond(root, "project", "generate")
    generated = (root / INVENTORY).read_bytes()
    ignore = root / ".gitignore"
    existing = ignore.read_bytes() if ignore.exists() else b"/workspace-personal/"
    ignore.write_bytes(existing)
    local = root / "almond.local.toml"
    machine_value = "ALMOND_WORKSTATION_ONLY/config.doxy"
    private = f'[quality]\ndoxygen_config = "{machine_value}"\n'.encode()
    local.write_bytes(private)
    almond(root, "project", "generate", "--check")
    assert not json.loads(almond(root, "project", "generate", "--restore-generated").stdout)["changed"]
    assert (root / INVENTORY).read_bytes() == generated and ignore.read_bytes() == existing

    fresh = work / "fresh"
    fresh.mkdir()
    add_ignores(SimpleNamespace(root=fresh))
    assert "/almond.local.toml" in (fresh / ".gitignore").read_text(encoding="utf-8").splitlines()
    add_ignores(SimpleNamespace(root=root))
    assert "/almond.local.toml" not in ignore.read_text(encoding="utf-8").splitlines()
    assert ignore.read_bytes().endswith(existing)

    exported = conan.run("export", root, "--no-remote", "--format=json", log=work / "export.log")
    reference = json.loads(exported.stdout)["reference"]
    for location in ((), ("--folder=export_source",)):
        directory = Path(conan.run("cache", "path", reference, *location).stdout.strip())
        assert (directory / "almond.toml").is_file()
        assert not list(directory.rglob(local.name))
        assert all(machine_value.encode() not in path.read_bytes() for path in directory.rglob("*") if path.is_file())
    assert local.read_bytes() == private
    print(f"Verified local settings, template ignores, existing files and Conan export boundaries in {work}")


def verify_toolchain_settings(args):
    root = args.work.resolve()
    root.mkdir(parents=True)
    almond(root, "project", "init", "--backend", "xmake", "--cppstd", "20", "--kind", "app", "--offline")
    detected = json.loads(almond(root, "env", "doctor", "--offline", "--json").stdout)
    paths = {"vs_root": detected["msvc"]["installation"], "clang_cl": detected["clang_cl"]["path"],
             "sdk_root": detected["sdk"]["root"]}
    local = root / "almond.local.toml"
    local.write_text("[toolchain]\n" + "".join(f"{key} = {json.dumps(value)}\n" for key, value in paths.items()),
                     encoding="utf-8")
    doctor = json.loads(almond(root, "env", "doctor", "--offline", "--json").stdout)
    assert doctor["msvc"]["installation"] == paths["vs_root"] and doctor["msvc"]["source"] == "explicit"
    assert doctor["clang_cl"]["path"] == paths["clang_cl"] and doctor["clang_cl"]["source"] == "explicit"
    assert doctor["sdk"]["root"] == paths["sdk_root"] and doctor["sdk"]["source"] == "explicit"
    selected = Project.load(root).prepare("debug")
    assert selected["configuration"]["compiler_path"] == doctor["msvc"]["path"]
    assert selected["configuration"]["sdk_version"] == doctor["sdk"]["version"]
    solution = json.loads(almond(root, "ide", "generate", "visual-studio", "--offline").stdout)
    assert solution["profiles"]["debug"]["available"]
    solution_dir = Path(solution["solution"]).parent
    launcher = (solution_dir / "profiles/debug.cmd").read_text(encoding="utf-8")
    assert selected["configuration"]["key"].rsplit("-", 1)[-1] in launcher

    local.write_text('[toolchain]\nsdk_root = "unavailable-sdk"\n', encoding="utf-8")
    result = almond(root, "env", "doctor", "--offline", "--json", check=False)
    assert result.returncode and "unavailable-sdk" in result.stderr
    explicit = json.loads(almond(root, "env", "doctor", "--sdk-root", paths["sdk_root"], "--offline", "--json").stdout)
    assert explicit["sdk"] == doctor["sdk"]
    pin = almond(root, "env", "doctor", "--sdk-root", paths["sdk_root"], "--sdk-version", "0.0.0.0",
                 "--offline", check=False)
    assert pin.returncode and "Profile expects sdk_version" in pin.stderr
    print(f"Verified toolchain overrides, pins, preparation and generated IDE projects in {root}")


def verify_xmake(args):
    root, conan, windows = recipe_workspace(args)
    work = root.parent
    os.environ["XMAKE_GLOBALDIR"] = str(work / "xg")
    create_provider(conan, root, fixture_profiles(windows, work), work / "provider.log")
    project = SimpleNamespace(root=root)
    for name, standard, ffi in (("debug", 20, False), ("release-ffi", 23, True)):
        report, _ = install_profile(root, conan, windows, name, ffi=ffi)
        metadata = report.parent
        xmake_run(project, metadata, "f")
        xmake_run(project, metadata, "build", ("-y",))
        databases = work / f"db-{name}"
        xmake_run(project, metadata, "project", ("-k", "compile_commands", databases))
        rows = json.loads((databases / "compile_commands.json").read_text(encoding="utf-8"))
        math, = [row for row in rows if Path(row["file"]).name == "math.cpp"]
        invocation = math.get("command") or " ".join(math["arguments"])
        if f"std:c++{standard}" not in invocation:
            raise SetupError(f"Xmake did not apply C++{standard}: {invocation}")
        if any(Path(row["file"]).name == "ffi.cpp" for row in rows) != ffi:
            raise SetupError(f"Unexpected Xmake FFI selection for {name}.")
        xmake_run(project, metadata, "run", ("cpp-probe",))
        if ffi:
            xmake_run(project, metadata, "run", ("c-probe",))
    print(f"Built and ran the managed Xmake targets in C++20 and C++23 with conditional FFI in {work}")


def verify_bazel(args):
    root, conan, windows = recipe_workspace(args)
    work = root.parent
    binary = args.bazel.resolve() if args.bazel else shutil.which("bazel")
    if not binary:
        raise SetupError("Provide the pinned Bazel executable with --bazel.")
    create_provider(conan, root, fixture_profiles(windows, work), work / "provider.log")
    for name, standard, ffi in (("debug", 20, False), ("release-ffi", 23, True)):
        report, _ = install_profile(root, conan, windows, name, ffi=ffi, backend="bazel")
        selected = configuration(windows, "msvc", standard, "debug" if name == "debug" else "release", "dynamic")
        flags, native_env = bazel_settings(selected)
        environment = {**os.environ, **native_env, "ALMOND_MANAGED_SELECTION": str(report)}
        command = [binary, f"--output_user_root={work / 'b'}"]
        if args.bazel_install_base:
            command.append(f"--install_base={args.bazel_install_base.resolve()}")
        common = ["--lockfile_mode=update", "--noshow_progress"]
        if args.bazel_repository_cache:
            common.append(f"--repository_cache={args.bazel_repository_cache.resolve()}")
        labels = ["//consumers:cpp-probe"] + (["//consumers:c-probe"] if ffi else [])
        result = run_logged([*command, "query", *common, "//..."], work / f"bazel-query-{name}.log",
                            cwd=root, env=environment).stdout
        if "//consumers:cpp-probe" not in result or ("//bindings/c:almond-math-ffi\n" in result) != ffi:
            raise SetupError(f"Bazel did not declare the expected package labels for {name}.")
        run_logged([*command, "test", *common, *flags, "--test_output=errors", *labels],
                   work / f"bazel-test-{name}.log", cwd=root, env=environment, timeout=360)
    print(f"Built and ran managed Bazel targets across packages with conditional FFI in {work}")


def verify_bazel_drift(args):
    root = fixture_copy(args.work)
    work = root.parent
    manifest = root / "almond.toml"
    manifest.write_text(manifest.read_text(encoding="utf-8").split("[[dependencies.host]]", 1)[0], encoding="utf-8")
    core = root / "include/almond/core.hpp"
    core.write_text(core.read_text(encoding="utf-8").replace("#include <manifest_constants.hpp>\n\n", "")
                    .replace("return fixture_base;", "return 6;"), encoding="utf-8")
    math = root / "src/math.cpp"
    math.write_text(math.read_text(encoding="utf-8").replace("#include <manifest_scale.hpp>\n\n", "")
                    .replace("fixture_scale", "7"), encoding="utf-8")
    almond(root, "project", "generate")
    windows = discover_profile_environment(args, read_manifest(DEFAULT_MANIFEST))
    conan = Conan(work / "conan")
    conan.run("export", ROOT / "conan/almond-build", "--no-remote", log=work / "integration.log")
    report, _ = install_profile(root, conan, windows, "debug", backend="bazel")
    if json.loads(report.read_text(encoding="utf-8"))["graph"]:
        raise SetupError("Drift fixture must have an empty package graph.")
    binary = args.bazel.resolve() if args.bazel else shutil.which("bazel")
    if not binary:
        raise SetupError("Provide the pinned Bazel executable with --bazel.")
    flags, native_env = bazel_settings(configuration(windows, "msvc", 20, "debug", "dynamic"))
    env = {**os.environ, **native_env, "ALMOND_MANAGED_SELECTION": str(report)}
    command = [binary, f"--output_user_root={work / 'b'}", "build", "--lockfile_mode=update", *flags,
               "//consumers:cpp-probe"]
    run_logged(command, work / "warm.log", env=env, cwd=root)
    for label, path, diagnostic in (
        ("manifest", manifest, "Stale generated project: almond.toml"),
        ("generated", root / ".almond/model.json", "Stale generated project: .almond/model.json"),
        ("metadata", report.with_name("almond-deps.json"), "Conan metadata changed: almond-deps.json"),
    ):
        original = path.read_bytes()
        try:
            path.write_bytes(original + b"\n")
            failure = run_logged(command, work / f"stale-{label}.log", env=env, cwd=root, check=False)
            if failure.returncode == 0 or diagnostic not in failure.stderr:
                raise SetupError(f"Bazel did not reject stale {label}: {failure.stderr[-3000:]}")
        finally:
            path.write_bytes(original)
        run_logged(command, work / f"restored-{label}.log", env=env, cwd=root)
    print(f"Verified warm Bazel manifest, generated-file, and Conan-metadata drift without packages in {work}")


def verify_native_drift(args):
    root, conan, windows = recipe_workspace(args)
    work = root.parent
    os.environ["PATH"] = os.pathsep.join(
        entry for entry in os.environ["PATH"].split(os.pathsep)
        if entry and not shutil.which("almond", path=entry.strip('"'))
    )
    conan.env["PATH"] = os.environ["PATH"]
    if shutil.which("almond"):
        raise SetupError("Native verification requires PATH without the almond command.")
    os.environ["XMAKE_GLOBALDIR"] = conan.env["XMAKE_GLOBALDIR"] = str(work / "xg")
    arguments = fixture_profiles(windows, work)
    create_provider(conan, root, arguments, work / "provider.log")
    report, _ = install_profile(root, conan, windows, "debug")
    metadata = report.parent
    project = SimpleNamespace(root=root)
    xmake_run(project, metadata, "f")
    xmake_run(project, metadata, "build", ("-y",))
    xmake_run(project, metadata, "run", ("cpp-probe",))

    def rejected(operation, arguments, diagnostic, log):
        try:
            xmake_run(project, metadata, operation, arguments)
        except SetupError:
            source = metadata / f"xmake-{operation}.log"
            shutil.copyfile(source, work / log)
            diagnostics = (diagnostic,) if isinstance(diagnostic, str) else diagnostic
            output = source.read_text(encoding="utf-8")
            if any(message in output for message in diagnostics):
                return
            raise
        raise SetupError(f"Native Xmake accepted incompatible settings, expected {diagnostic}.")

    for key, override, diagnostic in (("shared", "--shared=y", "Conan/Xmake option mismatch for shared"),
                                      ("runtime", "--runtimes=MTd", "runtimes: expected MDd")):
        rejected("f", (override,), diagnostic, f"xmake-{key}.log")
        xmake_run(project, metadata, "f")
    deps = metadata / "almond-deps.json"
    original = deps.read_bytes()
    changed = json.loads(original)
    changed["components"].pop(f"{REFERENCE.split('/')[0]}::scale")
    try:
        deps.write_text(json.dumps(changed), encoding="utf-8")
        diagnostic = "Conan metadata changed: almond-deps.json"
        guard = run_logged([sys.executable, "-B", root / ".almond/managed_guard.py", "--root", root,
                            "--prepared", report, "--backend", "xmake"], work / "xmake-guard.log", check=False)
        assert guard.returncode and diagnostic in guard.stderr
        # Either Xmake hook may diagnose this before compilation starts.
        rejected("build", ("-y",), (diagnostic, "Conan component almond-manifest-values::scale was not generated"),
                 "xmake-graph.log")
    finally:
        deps.write_bytes(original)
    xmake_run(project, metadata, "build", ("-y",))

    bad_crt = conan.run("install", root, *arguments, "-s:h", "compiler.runtime=static", "--no-remote",
                        "-of", work / "bad-crt", log=work / "conan-crt.log", check=False)
    if bad_crt.returncode == 0 or "compiler.runtime expected dynamic, got static" not in bad_crt.stderr:
        raise SetupError("Conan accepted a host CRT incompatible with the selected manifest profile.")
    lock = root / "conan.lock"
    conan.run("lock", "create", root, *arguments, "--no-remote", "--lockfile-out", lock, log=work / "lock.log")
    command = ["create", root, *arguments, "--no-remote", "--lockfile", lock, "--format=json"]
    manifest = root / "almond.toml"
    original = manifest.read_bytes()
    try:
        manifest.write_bytes(original + b"\n")
        failure = conan.run(*command, log=work / "conan-stale.log", check=False)
        if failure.returncode == 0 or "Stale generated project: almond.toml" not in failure.stderr:
            raise SetupError("Conan accepted a stale managed recipe.")
    finally:
        manifest.write_bytes(original)
    created = conan.run(*command, log=work / "create.log")
    nodes = json.loads(created.stdout)["graph"]["nodes"].values()
    package = next(Path(node["package_folder"]) for node in nodes if node.get("name") == "almond-math")
    for path in ("include/almond/core.hpp", "include/almond/math.hpp", "lib/almond-math.lib"):
        if not (package / path).is_file():
            raise SetupError(f"Native Xmake package is missing {path}: {list(package.rglob('*'))}")
    print(f"Verified native Xmake and Conan build, packaging and mismatches without almond in PATH in {work}")


def verify_migration(args):
    work = args.work.resolve()
    root = fixture_copy(work / "adoption")
    (root / "almond.toml").unlink()
    almond(root, "project", "init", "--native", "--backend", "xmake", "--cppstd", "20", "--kind", "app", "--offline")
    names = ("almond.toml", "xmake.lua", "conanfile.py", "conan.lock", ".gitignore")

    def snapshot():
        return {name: (root / name).read_bytes() for name in names}

    native_before = snapshot()
    (root / "conan.lock").unlink()
    almond(root, "project", "init", "--offline")
    prior = snapshot()
    assert {key: value for key, value in prior.items() if key != "conan.lock"} == {
        key: value for key, value in native_before.items() if key != "conan.lock"
    }
    assert almond(root, "project", "init", "--managed", "--offline", check=False).returncode
    assert snapshot() == prior
    almond(root, "project", "adopt", "--backend", "xmake", "--offline")
    if snapshot() != prior:
        raise SetupError("Ordinary adoption rewrote native files.")
    candidate = root.parent / "candidate.toml"
    text = (ROOT / "docs/guides/managed-project.md").read_text(encoding="utf-8").split("```toml\n", 1)[1]
    text = text.split("```", 1)[0].replace('["xmake", "bazel"]', '["xmake"]')
    candidate.write_text(text, encoding="utf-8")
    command = ["project", "adopt", "--managed", "--manifest", candidate, "--offline"]
    reviewed = json.loads(almond(root, *command).stdout)
    if "xmake.lua" not in reviewed["replace"] or snapshot() != prior or (root / INVENTORY).exists():
        raise SetupError("Migration preview did not preserve the current files.")
    refused = almond(root, *command, "--apply", "0" * 24, check=False)
    if refused.returncode == 0 or snapshot() != prior:
        raise SetupError("Migration accepted an unreviewed candidate.")
    almond(root, *command, "--apply", reviewed["candidate"])
    almond(root, "project", "generate", "--check")
    if (root / "conan.lock").read_bytes() != prior["conan.lock"]:
        raise SetupError("Compatible adoption changed the existing Conan lock.")
    almond(root, "project", "adopt", "--managed", "--rollback", reviewed["candidate"])
    if snapshot() != prior or (root / INVENTORY).exists():
        raise SetupError("Migration rollback did not restore the checkout.")

    for schema in (1, 2):
        fresh = work / f"managed-{schema}"
        fresh.mkdir()
        almond(fresh, "project", "init", "--backend", "xmake", "--cppstd", "23", "--kind", "library", "--offline")
        path = fresh / "almond.toml"
        if schema == 1:
            path.write_text(path.read_text(encoding="utf-8").replace("schema = 2", "schema = 1", 1), encoding="utf-8")
            almond(fresh, "project", "generate")
        (fresh / "conan.lock").unlink()
        manifest = path.read_bytes()
        almond(fresh, "project", "init", "--offline")
        almond(fresh, "project", "generate", "--check")
        assert (fresh / "conan.lock").is_file() and path.read_bytes() == manifest
        assert load_model(fresh)["schema"] == schema
        assert almond(fresh, "project", "init", "--native", "--offline", check=False).returncode
        assert path.read_bytes() == manifest

    occupied = work / "occupied"
    occupied.mkdir()
    definition = occupied / "BUILD.bazel"
    definition.write_bytes(b"# existing build definition\n")
    result = almond(occupied, "project", "init", "--backend", "bazel", "--cppstd", "20", "--kind", "app", check=False)
    assert result.returncode and "project adopt" in result.stderr
    assert definition.read_bytes() == b"# existing build definition\n" and not (occupied / "almond.toml").exists()
    print(f"Verified managed init, legacy adoption, migration review, acceptance and rollback in {args.work}")


def verify_bazel_ownership(args):
    work = args.work.resolve()
    os.environ["ALMOND_BAZEL_OUTPUT_ROOT"] = str(work / "b")
    for build in ("BUILD", "BUILD.bazel"):
        root = fixture_copy(work / build)
        path = root / build
        path.write_bytes(b"# handwritten Bazel package\n")
        for flags in ((), ("--check",), ("--restore-generated",)):
            result = almond(root, "project", "generate", *flags, check=False)
            assert result.returncode and "ownership conflict" in result.stderr and build in result.stderr
            assert path.read_bytes() == b"# handwritten Bazel package\n" and not (root / INVENTORY).exists()

    root = fixture_copy(work / "migration")
    manifest = root / "almond.toml"
    candidate = work / "candidate.toml"
    candidate.write_text(manifest.read_text(encoding="utf-8").split("[[dependencies.host]]", 1)[0], encoding="utf-8")
    manifest.unlink()
    (root / "xmake.lua").write_text('set_project("math")\n', encoding="utf-8")
    (root / "conanfile.py").write_text("from conan import ConanFile\n\nclass Native(ConanFile):\n"
                                      '    python_requires = "almond-build/0.1.0"\n', encoding="utf-8")
    (root / "MODULE.bazel").write_text('module(name = "math")\n', encoding="utf-8")
    native = root / "BUILD.bazel"
    native.write_text("# Existing Bazel build\n", encoding="utf-8")
    seed_bazel(args, root)
    rc = root / ".bazelrc"
    rc.write_text(rc.read_text(encoding="utf-8") + "import %workspace%/local.bazelrc\n", encoding="utf-8")
    (root / "local.bazelrc").write_text("common --noshow_progress\n", encoding="utf-8")
    originals = {path: path.read_bytes() for path in (native, rc, root / "local.bazelrc")}
    command = ["project", "adopt", "--managed", "--manifest", candidate, "--offline"]
    shadowed = fixture_copy(work / "shadowed-migration")
    shadow = shadowed / "BUILD"
    shadow.write_text("# Bazel would prefer BUILD.bazel after migration\n", encoding="utf-8")
    refused = almond(shadowed, *command, check=False)
    assert refused.returncode and "would shadow BUILD" in refused.stderr
    assert shadow.read_text(encoding="utf-8").startswith("# Bazel") and not (shadowed / INVENTORY).exists()
    almond(root, "project", "adopt", "--backend", "xmake", "--cppstd", "20", "--kind", "library", "--offline")
    assert all(path.read_bytes() == value for path, value in originals.items())
    reviewed = json.loads(almond(root, *command).stdout)
    assert "BUILD.bazel" in reviewed["replace"]
    assert all(path.read_bytes() == value for path, value in originals.items())
    almond(root, *command, "--apply", reviewed["candidate"])
    almond(root, "project", "generate", "--check")
    assert "BUILD.bazel" in json.loads((root / INVENTORY).read_text(encoding="utf-8"))["outputs"]
    assert rc.read_bytes() == originals[rc] and (root / "local.bazelrc").read_bytes() == originals[root / "local.bazelrc"]
    almond(root, "project", "adopt", "--managed", "--rollback", reviewed["candidate"])
    assert all(path.read_bytes() == value for path, value in originals.items())
    print(f"Verified Bazel build-file ownership, native adoption, reviewed transfer and rc imports in {work}")


def verify_preparation(args):
    root = fixture_copy(args.work)
    work = root.parent
    almond(root, "project", "generate")
    project = Project.load(root)
    conan = project_conan(project)
    prepared = project.prepare("release-ffi", args)
    create_provider(conan, root, profiles(Path(prepared["profiles"]["directory"])), work / "provider.log")
    lock = create_lock(project, offline=True)
    output = set()
    logical = None
    for backend in ("xmake", "bazel"):
        response = almond(root, "deps", "sync", "--profile", "release-ffi", "--backend", backend, "--offline")
        report = json.loads(response.stdout)
        metadata = Path(report["metadata"])
        output.add(metadata)
        native = work / f"native-{backend}"
        conan.run("install", root, *profiles(Path(report["profiles"]["directory"])), "--no-remote",
                  "--lockfile", lock, "-of", native, log=work / f"native-{backend}.log")
        raw, = native.rglob("almond-managed.json")
        cli = metadata / raw.name
        native_data = json.loads(raw.read_text(encoding="utf-8"))
        cli_data = json.loads(cli.read_text(encoding="utf-8"))
        for field in ("configuration", "graph", "dependencies", "components"):
            if cli_data[field] != native_data[field]:
                raise SetupError(f"Native and CLI {backend} preparation disagree about {field}.")
        actual = cli_data["configuration"]
        if actual["profile"] != "release-ffi" or actual["backend"] != backend or not actual["options"]["ffi"]:
            raise SetupError(f"Expected the requested FFI configuration: {actual}")
        interfaces = cli.with_name("almond-deps.json").read_bytes()
        if interfaces != raw.with_name("almond-deps.json").read_bytes():
            raise SetupError(f"Native and CLI {backend} component metadata differ.")
        portable = (cli_data["graph"], cli_data["components"], interfaces)
        if logical is not None and portable != logical:
            raise SetupError("Xmake and Bazel received different Conan component interfaces.")
        logical = portable
    if len(output) != 2:
        raise SetupError("The builders share an output directory.")
    print(f"Verified native and CLI preparation, one Conan graph and isolated output for both builders in {work}")


def seed_bazel(args, root):
    cache = root / "build/tools"
    bazel_entry = read_manifest(DEFAULT_MANIFEST)["tools"]["bazel"]
    binary = cached_tool(cache, "bazel", bazel_entry)
    mapping = bazelisk_mapping(cache, bazel_entry)
    binary.parent.mkdir(parents=True)
    mapping.parent.mkdir(parents=True)
    shutil.copyfile(args.bazel.resolve(), binary)
    mapping.write_text(bazel_entry["sha256"], encoding="ascii")
    config = []
    if install := getattr(args, "bazel_install_base", None):
        config.append(f'startup --install_base="{install.resolve().as_posix()}"')
    if args.bazel_repository_cache:
        cache_root = args.bazel_repository_cache.resolve().as_posix()
        config.append(f'common --repository_cache="{cache_root}"')
    if config:
        (root / ".bazelrc").write_text("\n".join(config) + "\n", encoding="utf-8")


def verify_cli_wheel(args):
    root = fixture_copy(args.work)
    work = root.parent
    windows = discover_profile_environment(args, read_manifest(DEFAULT_MANIFEST))
    project = Project.load(root)
    manifest = root / "almond.toml"
    manifest.write_text(manifest.read_text(encoding="utf-8") +
                        '\n[targets.cpp-sample]\nkind = "executable"\nbazel_package = "consumers"\n'
                        'sources = ["consumers/check.cpp"]\ndeps = ["math"]\n', encoding="utf-8")
    conan = project_conan(project)
    create_provider(conan, root, fixture_profiles(windows, work), work / "preseed-provider.log")
    seed_bazel(args, root)
    cli = args.almond.resolve()
    env = {**os.environ, "PYTHONUTF8": "1", "ALMOND_BAZEL_OUTPUT_ROOT": str(work / "b")}
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)

    def command(log, *cli_args):
        return run_logged([cli, "--workspace", root, *cli_args], work / f"{log}.log", env=env, cwd=root).stdout

    command("version", "--version")
    command("initialize", "project", "init", "--managed")
    for lock in ("conan.lock", "MODULE.bazel.lock"):
        if not (root / lock).is_file():
            raise SetupError(f"CLI initialization did not produce {lock}.")
    for backend in ("xmake", "bazel"):
        set_ide_backend(root, backend)
        command(f"{backend}-generate", "project", "generate")
        options = ("--backend", backend, "--profile", "release-ffi", "--offline")
        environment = json.loads(command(f"{backend}-environment", "env", "setup", *options, "--json"))
        if environment["profile"] != "release-ffi" or environment["backend"] != backend:
            raise SetupError(f"CLI environment ignored the requested {backend} profile.")
        command(f"{backend}-build", "build", "project", *options, "--target", "c-probe")
        actual = command(f"{backend}-run", "build", "run", *options, "--target", "cpp-sample")
        if "almond-math-cpp" not in actual:
            raise SetupError(f"CLI run did not execute the {backend} example.")
        command(f"{backend}-test", "test", "run", *options)
        report = json.loads(command(f"{backend}-solution", "ide", "generate", "visual-studio", "--offline",
                                    "--targets", "cpp-sample"))
        solution = Path(report["solution"])
        if not solution.is_file() or report["backend"] != backend or "release-ffi" not in report["profiles"]:
            raise SetupError(f"CLI did not generate the requested {backend} solution.")
    created = json.loads(command("package", "package", "create", "--backend", "xmake",
                                 "--profile", "release-ffi", "--offline"))
    if not Path(created["directory"], "package.json").is_file() or "almond-math/0.1.0#" not in created["reference"]:
        raise SetupError(f"The installed CLI did not package the selected project: {created}")
    print(f"Verified an installed wheel with CLI setup, build, run, tests, package and both solutions in {work}")


def fixture_header_package(location, name, macro, value):
    include = location / "include"
    include.mkdir(parents=True, exist_ok=True)
    (include / f"{name}.h").write_text(f"#pragma once\n#define {macro} {value}\n", encoding="utf-8")
    (location / "conanfile.py").write_text(
        'from pathlib import Path\nfrom conan import ConanFile\n'
        'from conan.tools.files import copy\nfrom conan.tools.layout import basic_layout\n\n'
        'class Header(ConanFile):\n'
        f'    name = "{name}"\n    version = "1.0"\n'
        '    package_type = "header-library"\n    exports_sources = "include/*"\n\n'
        '    def layout(self):\n        basic_layout(self)\n\n'
        '    def package(self):\n'
        '        copy(self, "*.h", src=Path(self.source_folder) / "include", '
        'dst=Path(self.package_folder) / "include")\n', encoding="utf-8")
    return location


def verify_dependency_locks(args):
    root = fixture_copy(args.work)
    work = root.parent
    os.environ["ALMOND_BAZEL_OUTPUT_ROOT"] = str(work / "b")
    seed_bazel(args, root)
    manifest = root / "almond.toml"
    marker = "# qualification comment retained by dependency edits"
    table = tomllib.loads(manifest.read_text(encoding="utf-8"))
    profile_rows = table["profiles"]
    content = manifest.read_text(encoding="utf-8")
    # Keep one host configuration for each lock rehearsal.
    for name in profile_rows.keys() - {"debug"}:
        start = content.index(f"[profiles.{name}]")
        end = content.index("\n\n", start)
        content = content[:start] + content[end + 2:]
    manifest.write_text(marker + "\n" + content, encoding="utf-8")
    windows = discover_profile_environment(args, read_manifest(DEFAULT_MANIFEST))
    project = Project.load(root)
    conan = project_conan(project)
    arguments = fixture_profiles(windows, work)
    create_provider(conan, root, arguments, work / "provider.log")
    locked = fixture_header_package(work / "locked", "fixture-locked", "VALUE_LOCKED", 19)
    conan.run("create", locked, *arguments, "--no-remote", log=work / "locked-first.log")
    almond(root, "project", "init", "--managed")
    before = read_locks(root)
    original_bzlmod = before["MODULE.bazel.lock"]
    added = json.loads(almond(root, "deps", "add", "fixture-locked/1.0", "--target", "math", "--offline").stdout)
    initial = read_locks(root)
    if (added["status"] != "applied" or
            json.loads(before["conan.lock"])["requires"][0] not in json.loads(initial["conan.lock"])["requires"]):
        raise SetupError("Adding a compatible dependency did not extend the existing pins.")
    almond(root, "deps", "add", REFERENCE, "--target", "math", "--component", "constants",
           "--visibility", "public", "--offline")
    bindings = load_model(root)["dependencies"]["host"][0]["bindings"]
    if {row["component"] for row in bindings if row["target"] == "math"} != {"constants", "scale"}:
        raise SetupError("Adding a component overwrote an existing native binding.")

    fixture_header_package(locked, "fixture-locked", "VALUE_LOCKED", 20)
    conan.run("create", locked, *arguments, "--no-remote", log=work / "locked-second.log")
    current = read_locks(root)
    almond(root, "build", "project", "--backend", "xmake", "--offline")
    if read_locks(root) != (current | {"MODULE.bazel.lock": original_bzlmod}):
        raise SetupError("An ordinary managed build changed a lock.")
    reviewed = json.loads(almond(root, "deps", "update", "fixture-locked", "--preview", "--offline").stdout)
    if reviewed["status"] != "candidate" or read_locks(root)["conan.lock"] != current["conan.lock"]:
        raise SetupError("A revision changed without confirmation.")
    almond(root, "deps", "lock", "apply", reviewed["id"])
    if read_locks(root)["conan.lock"] == current["conan.lock"]:
        raise SetupError("The reviewed revision was not applied.")

    vendor = fixture_header_package(root / "vendor/local", "fixture-vendor", "VALUE_VENDOR", 12)
    almond(root, "deps", "vendor", "add", vendor, "--target", "math", "--offline")
    editable = fixture_header_package(work / "editable", "fixture-editable", "VALUE_EDITABLE", 10)
    git_env = {**os.environ, "GIT_AUTHOR_NAME": "Almond Build Qualification",
               "GIT_COMMITTER_NAME": "Almond Build Qualification", "GIT_AUTHOR_EMAIL": "test@example.invalid",
               "GIT_COMMITTER_EMAIL": "test@example.invalid"}
    for checkout in (root, editable):
        run_logged(["git", "init", checkout], work / "git-init.log", env=git_env)
    run_logged(["git", "-C", editable, "add", "conanfile.py", "include"], None, env=git_env)
    run_logged(["git", "-C", editable, "commit", "-m", "Header-only editable fixture"], None, env=git_env)
    almond(root, "deps", "editable", "add", editable.as_posix(), "--conan-ref", "fixture-editable/1.0",
           "--target", "math", "--offline")
    if "fixture-editable/1.0" not in conan.editables():
        raise SetupError("The editable submodule was not registered.")
    math = root / "src/math.cpp"
    text = math.read_text(encoding="utf-8")
    math.write_text("#include <fixture-editable.h>\n#include <fixture-locked.h>\n#include <fixture-vendor.h>\n"
                    + text.replace("return base() * fixture_scale;",
                                   "return VALUE_EDITABLE + VALUE_LOCKED + VALUE_VENDOR;"), encoding="utf-8")
    for backend in ("xmake", "bazel"):
        almond(root, "test", "run", "--backend", backend, "--profile", "debug", "--offline")
    almond(root, "deps", "bzlmod", "check", "--offline")
    if marker not in manifest.read_text(encoding="utf-8") or read_locks(root)["MODULE.bazel.lock"] != original_bzlmod:
        raise SetupError("Dependency edits changed unrelated content or the Bzlmod lock.")
    print(f"Verified managed lock preservation, reviewed revision, component bindings, vendor and editable in {work}")


def extension_text(section, name, backend, layout):
    if layout == "nested":
        section = section.replace(f"[extensions.{name}]", f"[{backend}.extensions.{name}]", 1)
        section = section.replace(f'backend = "{backend}"\n', "", 1)
    return section


def add_documented_extension(root, name, backend, layout, extra=""):
    guide = (ROOT / "docs/guides/managed-project.md").read_text(encoding="utf-8")
    header = f"[extensions.{name}]"
    start = guide.index(header)
    section = guide[start:guide.index("```", start)]
    manifest = root / "almond.toml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "\n" + extra +
                        extension_text(section, name, backend, layout), encoding="utf-8")
    almond(root, "project", "generate")


def verify_extension_identity(args):
    root = fixture_copy(args.work / "move")
    fresh = fixture_copy(args.work / "fresh")
    add_documented_extension(root, "math-codegen", "xmake", "legacy")
    add_documented_extension(fresh, "math-codegen", "xmake", "nested")
    project = Project.load(root)
    conan = project_conan(project)
    prepared = project.prepare("debug", args)
    create_provider(conan, root, profiles(Path(prepared["profiles"]["directory"])), root.parent / "provider.log")
    lock = create_lock(project, offline=True)
    shutil.copyfile(lock, fresh / lock.name)

    def sync(backend):
        return json.loads(almond(root, "deps", "sync", "--profile", "debug", "--backend", backend, "--offline").stdout)

    backends = ("xmake", "bazel")
    before = {backend: sync(backend) for backend in backends}
    inventory = (root / INVENTORY).read_bytes()
    locked = lock.read_bytes()
    manifest = root / "almond.toml"
    moved = (fresh / "almond.toml").read_text(encoding="utf-8")
    manifest.write_text(moved, encoding="utf-8")
    (fresh / "conan.lock").write_bytes(locked)
    almond(root, "project", "generate", "--check")
    assert not json.loads(almond(root, "project", "generate").stdout)["changed"]
    for backend, report in before.items():
        selection = Path(report["metadata"]) / "almond-managed.json"
        checked = verify_prepared(root, selection, {"backend": backend, "profile": "debug"})
        native = run_logged([sys.executable, "-B", root / ".almond/managed_guard.py", "--root", root,
                             "--prepared", selection, "--backend", backend], None, cwd=root)
        assert native.stdout.strip() == checked["generated"]
        independent = Project.load(fresh, backend=backend).prepare("debug", args)
        assert independent["configuration"]["key"] == report["configuration"]["key"]
        repeat = sync(backend)
        assert repeat["configuration"] == report["configuration"] and repeat["metadata"] == report["metadata"]
    assert (root / INVENTORY).read_bytes() == inventory and lock.read_bytes() == locked

    manifest.write_text(moved.replace('outputs = ["value.cpp"]', 'outputs = ["other.cpp"]'), encoding="utf-8")
    stale = almond(root, "deps", "sync", "--profile", "debug", "--offline", check=False)
    assert stale.returncode and "Stale generated project: almond.toml" in stale.stderr
    print(f"Verified the preparation key, saved metadata, generated ownership and build drift in {args.work}")


def verify_conan_extension(args):
    root, conan, windows = recipe_workspace(args)
    work = root.parent
    generate = """[extensions.generate-notes]
backend = "conan"
path = "extensions/package_assets.py"
symbol = "install_notes"
stage = "generate"
targets = ["math"]
when.profiles = ["debug"]
inputs = ["extensions/notes.txt"]
outputs = ["notes.txt"]

"""
    add_documented_extension(root, "package-notes", "conan", args.extension_layout,
                             extension_text(generate, "generate-notes", "conan", args.extension_layout))
    arguments = fixture_profiles(windows, work)
    create_provider(conan, root, arguments, work / "provider.log")
    debug, _ = install_profile(root, conan, windows, "debug")
    release, _ = install_profile(root, conan, windows, "release")
    notes = (root / "extensions/notes.txt").read_bytes()
    generated = debug.parent / "extensions/generate-notes/notes.txt"
    if generated.read_bytes() != notes or (release.parent / "extensions/generate-notes").exists():
        raise SetupError("Conan generate did not apply the hook only to the debug profile.")
    if (debug.parent / "extensions/package-notes").exists():
        raise SetupError("Conan ran a package-stage hook during install.")
    created = conan.run("create", root, *arguments, "--no-remote", "--format=json", log=work / "extension.log")
    nodes = json.loads(created.stdout)["graph"]["nodes"].values()
    node = next(node for node in nodes if node.get("name") == "almond-math")
    exports = Path(conan.run("cache", "path", node["ref"], "--folder=export_source").stdout.strip())
    if not (exports / "extensions/package_assets.py").is_file():
        raise SetupError("Conan did not export the documented extension module.")
    note = Path(node["package_folder"]) / "res/almond/package-notes/notes.txt"
    if note.read_bytes() != notes or note.parent.with_name("generate-notes").exists():
        raise SetupError("The package did not install the declared extension artifact.")
    hook = root / "extensions/package_assets.py"
    with hook.open("a", encoding="utf-8") as output:
        output.write('\n\ndef conflicting_options(context):\n    context["options"]["shared"] = True\n')
    manifest = root / "almond.toml"
    head, last = manifest.read_text(encoding="utf-8").rsplit('symbol = "install_notes"', 1)
    manifest.write_text(head + 'symbol = "conflicting_options"' + last, encoding="utf-8")
    almond(root, "project", "generate")
    rejected = conan.run("create", root, *arguments, "--no-remote", log=work / "extension-conflict.log", check=False)
    if rejected.returncode == 0 or "Conan extension package-notes" not in rejected.stderr or (
        "options are read-only" not in rejected.stderr
    ):
        raise SetupError("Conan did not diagnose the handwritten option conflict.")
    print(f"Verified Conan generate and package hooks, profile selection, exports and option conflict in {work}")


def fixture_calls_generated_offset(root):
    source = root / "src/math.cpp"
    text = source.read_text(encoding="utf-8")
    source.write_text(text.replace("int almond::math::value", "int fixture_generated_offset();\n\nint almond::math::value")
                      .replace("base() * fixture_scale", "base() * fixture_scale + fixture_generated_offset()"),
                      encoding="utf-8")


def verify_xmake_extension(args):
    root, conan, windows = recipe_workspace(args)
    work = root.parent
    os.environ["XMAKE_GLOBALDIR"] = str(work / "xg")
    add_documented_extension(root, "math-codegen", "xmake", args.extension_layout)
    fixture_calls_generated_offset(root)
    create_provider(conan, root, fixture_profiles(windows, work), work / "provider.log")
    report, _ = install_profile(root, conan, windows, "debug")
    project = SimpleNamespace(root=root)
    metadata = report.parent
    xmake_run(project, metadata, "f")
    xmake_run(project, metadata, "build", ("-y",))
    xmake_run(project, metadata, "run", ("cpp-probe",))
    toolchain = json.loads((metadata / "almond-toolchain.json").read_text(encoding="utf-8"))
    output = Path(toolchain["builddir"]) / "gen/almond-math/math-codegen/value.cpp"
    mtime = output.stat().st_mtime_ns
    xmake_run(project, metadata, "build", ("-y",))
    if mtime != output.stat().st_mtime_ns:
        raise SetupError("Xmake regenerated an unchanged translation unit.")
    source = root / "extensions/value.cpp.in"
    source.write_text(source.read_text(encoding="utf-8").replace("return 0;", "return 1;"), encoding="utf-8")
    probe = root / "consumers/check.cpp"
    probe.write_text(probe.read_text(encoding="utf-8").replace("!= 42", "!= 43"), encoding="utf-8")
    xmake_run(project, metadata, "build", ("-y",))
    xmake_run(project, metadata, "run", ("cpp-probe",))
    if "return 1;" not in output.read_text(encoding="utf-8") or mtime == output.stat().st_mtime_ns:
        raise SetupError("Xmake did not regenerate the translation unit after its input changed.")

    rule = root / "extensions/xmake_codegen.lua"
    original = rule.read_text(encoding="utf-8")
    for property_name, setter, diagnostic in (("kind", 'target:set("kind", "shared")', "kind must be static"),
                                              ("standard", 'target:set("languages", "c++23")', "standard must be c++20")):
        rule.write_text(original + f'\n    on_load(function(target)\n        {setter}\n    end)\n',
                        encoding="utf-8")
        try:
            xmake_run(project, metadata, "f")
        except SetupError:
            log = metadata / "xmake-f.log"
            shutil.copyfile(log, work / f"xmake-conflict-{property_name}.log")
            failure = log.read_text(encoding="utf-8")
            if "math-codegen" in failure and diagnostic in failure:
                continue
            raise
        raise SetupError(f"Xmake accepted a handwritten {property_name} conflict.")
    print(f"Verified the Xmake rule's output, input tracking and protected target settings in {work}")


def verify_bazel_extension(args):
    root, conan, windows = recipe_workspace(args)
    work = root.parent
    manifest = root / "almond.toml"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace("consumers/check.cpp", "consumers/check_resource.cpp"),
                        encoding="utf-8")
    later = """[extensions.bazel-order]
backend = "bazel"
path = "extensions/bazel_codegen.bzl"
symbol = "check_order"
targets = ["math"]

"""
    add_documented_extension(root, "bazel-codegen", "bazel", args.extension_layout,
                             '[bazel.modules]\nbazel_skylib = "1.9.0"\n\n' +
                             extension_text(later, "bazel-order", "bazel", args.extension_layout))
    macro = root / "extensions/bazel_codegen.bzl"
    with macro.open("a", encoding="utf-8") as output:
        output.write('\n\ndef check_order(context):\n'
                     '    if not native.existing_rule("bazel-codegen_source"):\n'
                     '        fail("The source-generating extension must precede %s" % context.extension)\n')
    if 'bazel_dep(name = "bazel_skylib", version = "1.9.0")' not in (root / "MODULE.bazel").read_text(
        encoding="utf-8"
    ):
        raise SetupError("Bzlmod dependencies must coexist with managed Bazel extensions.")
    fixture_calls_generated_offset(root)
    create_provider(conan, root, fixture_profiles(windows, work), work / "provider.log")
    report, _ = install_profile(root, conan, windows, "debug", backend="bazel")
    seed_bazel(args, root)
    flags, native_env = bazel_settings(configuration(windows, "msvc", 20, "debug", "dynamic"))
    env = {**os.environ, **native_env, "ALMOND_MANAGED_SELECTION": str(report)}
    command = [args.bazel.resolve(), f"--output_user_root={work / 'b'}"]
    options = ["--lockfile_mode=update", *flags, "--noshow_progress"]
    test = [*command, "test", *options, "--test_output=all", "//consumers:cpp-probe"]
    run_logged(test, work / "initial.log", env=env, cwd=root)
    bin_dir = Path(run_logged([*command, "info", *options, "bazel-bin"], work / "bin-dir.log",
                              env=env, cwd=root).stdout.strip())
    generated = bin_dir / "generated_value.cpp"
    stamp = generated.stat().st_mtime_ns
    run_logged(test, work / "up-to-date.log", env=env, cwd=root)
    if generated.stat().st_mtime_ns != stamp:
        raise SetupError("Bazel regenerated an unchanged translation unit.")
    source = root / "extensions/value.cpp.in"
    source.write_text(source.read_text(encoding="utf-8").replace("return 0;", "return 1;"), encoding="utf-8")
    probe = root / "consumers/check_resource.cpp"
    probe.write_text(probe.read_text(encoding="utf-8").replace("== 42", "== 43"), encoding="utf-8")
    run_logged(test, work / "updated.log", env=env, cwd=root)
    if "return 1;" not in generated.read_text(encoding="utf-8") or generated.stat().st_mtime_ns == stamp:
        raise SetupError("Bazel did not regenerate the declared output when its input changed.")
    macro.write_text("def check_order(context):\n    pass\n\n"
                     "def math_codegen(context):\n    native.filegroup(name = context.name)\n", encoding="utf-8")
    failure = run_logged(test, work / "conflict.log", env=env, cwd=root, check=False)
    if failure.returncode == 0 or "Bazel extension bazel-codegen for //:almond-math" not in failure.stderr or (
        "conflicts with managed target math" not in failure.stderr
    ):
        raise SetupError("Bazel did not diagnose the handwritten target collision.")
    print(f"Verified Bazel extension outputs, input tracking, runtime data and target conflicts in {work}")


def check_package_files(package, shared, ffi):
    expected = {"include/almond/core.hpp", "include/almond/math.hpp", "lib/almond-math.lib"}
    if shared:
        expected.add("bin/almond-math.dll")
    if ffi:
        expected.update(("include/almond_math_ffi.h", "lib/almond-math-ffi.lib", "bin/almond-math-ffi.dll"))
    actual = {file.relative_to(package).as_posix() for file in package.rglob("*")
              if file.is_file() and file.suffix.lower() in {".hpp", ".h", ".lib", ".dll", ".exe"}}
    if expected != actual:
        raise SetupError(f"Unexpected Conan package files: missing {expected - actual}, extra {actual - expected}.")


def verify_packaging(args):
    windows = discover_profile_environment(args, read_manifest(DEFAULT_MANIFEST))
    identities = set()
    for backend in ("xmake", "bazel"):
        root = fixture_copy(args.work / backend)
        work = root.parent
        os.environ["ALMOND_BAZEL_OUTPUT_ROOT"] = str(args.work.resolve() / "b")
        os.environ["ALMOND_BAZEL_PACKAGE_CACHE"] = str(args.work.resolve() / "bp")
        os.environ["ALMOND_BAZEL_REPOSITORY_CACHE"] = str(args.bazel_repository_cache.resolve())
        os.environ["ALMOND_BAZEL_PATH"] = str(args.bazel.resolve())
        if backend == "bazel":
            manifest = root / "almond.toml"
            original = manifest.read_text(encoding="utf-8")
            package_start = original.index("[package]")
            manifest.write_text(original[:package_start] +
                                original[package_start:].replace('backend = "xmake"', 'backend = "bazel"', 1),
                                encoding="utf-8")
            seed_bazel(args, root)
            shutil.copyfile(args.bzlmod_lock.resolve(), root / "MODULE.bazel.lock")
        almond(root, "project", "generate")
        project = Project.load(root)
        conan = project_conan(project)
        arguments = fixture_profiles(windows, work, "release", 23)
        create_provider(conan, root, arguments, work / "provider.log")
        create_lock(project, offline=True)
        for variant in ("release", "release-shared-ffi"):
            shared = variant.endswith("shared-ffi")
            prepared = project.prepare(variant)
            selected = profiles(Path(prepared["profiles"]["directory"]))
            if backend == "bazel" and shared:
                cli = json.loads(almond(root, "package", "create", "--profile", variant, "--offline").stdout)
                create_log = Path(cli["directory"]) / "create.log"
                graph = json.loads((Path(cli["directory"]) / "graph.json").read_text(encoding="utf-8"))
            else:
                create_log = work / f"create-{variant}.log"
                result = conan.run("create", root, *selected, "--no-remote", "--format=json", log=create_log)
                graph = json.loads(result.stdout)
            if f"{'Bazel' if backend == 'bazel' else 'Xmake'} host configuration" not in (
                create_log.read_text(encoding="utf-8")
            ):
                raise SetupError(f"Conan did not invoke the {backend} packager.")
            node = next(node for node in graph["graph"]["nodes"].values() if node.get("name") == "almond-math")
            if node["package_id"] in identities:
                raise SetupError(f"Package variant reused an existing package ID: {backend} / {variant}.")
            identities.add(node["package_id"])
            check_package_files(Path(node["package_folder"]), shared, shared)
    print(f"Verified both Conan packagers, four distinct IDs and exact public outputs in {args.work}")


def verify_package_consumers(args):
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    root = work / "consumer"
    shutil.copytree(FIXTURE / "package-consumer", root)
    os.environ["ALMOND_BAZEL_OUTPUT_ROOT"] = str(work / "b")
    producer = Conan(args.packages_from.resolve() / "xmake/math/build/conan-home")
    result = producer.run("list", "almond-math/0.1.0#latest", "--format=json")
    revisions = json.loads(result.stdout)["Local Cache"]["almond-math/0.1.0"]["revisions"]
    revision, = revisions
    (root / "almond.toml").write_text(f"""
schema = 1
[project]
backends = ["xmake", "bazel"]
cppstd = 23
default_profile = "release"
[package]
name = "fixture-consumer"
version = "1.0.0"
main_target = "cpp"
[profiles.release]
mode = "release"
[targets.cpp]
kind = "test"
sources = ["check.cpp"]
[targets.c]
kind = "test"
sources = ["check.c"]
[dependencies.options]
"almond-math/*:shared" = true
"almond-math/*:ffi" = true
[[dependencies.host]]
reference = "almond-math/0.1.0#{revision}"
bindings = [{{ target = "cpp", component = "math" }}, {{ target = "c", component = "ffi" }}]
""".lstrip(), encoding="utf-8")
    seed_bazel(args, root)
    consumer = Project.load(root)
    cache = project_conan(consumer)
    archive = work / "producer-cache.tgz"
    producer.run("cache", "save", "*:*", "--file", archive, log=work / "archive.log")
    cache.run("cache", "restore", archive, log=work / "restore.log")
    almond(root, "project", "init", "--managed")
    original = (root / "conan.lock").read_bytes()
    for backend in ("xmake", "bazel"):
        graph = json.loads(almond(root, "deps", "graph", "--backend", backend, "--offline").stdout)
        node = next(row for row in graph["packages"] if row["reference"] == "almond-math/0.1.0")
        if node["recipe_revision"] != revision or node["binary"] != "Cache":
            raise SetupError(f"{backend} did not consume the binary built by Xmake: {node}.")
        # A C-only first run cannot pick up a DLL deployed by the C++ consumer.
        almond(root, "build", "run", "--target", "c", "--backend", backend, "--offline")
        test = almond(root, "test", "run", "--backend", backend, "--offline", check=False)
        (work / f"consume-{backend}.log").write_text(test.stdout + test.stderr, encoding="utf-8")
        if test.returncode:
            raise SetupError(f"{backend} could not link and run the independent C++ and C consumers: {test.stderr}")
        if (root / "conan.lock").read_bytes() != original:
            raise SetupError(f"The {backend} consumer changed its Conan pins.")
    print(f"Verified native C and C++ consumers and shared + FFI runtime from the Xmake Conan package in {work}")


def set_ide_backend(root, backend):
    manifest = root / "almond.toml"
    before = manifest.read_text(encoding="utf-8")
    current = Project.load(root).backend
    updated = before.replace(f'backend = "{current}"\n', f'backend = "{backend}"\n', 1)
    if updated != before:
        manifest.write_text(updated, encoding="utf-8")


def choose_ide_backend(root, backend):
    set_ide_backend(root, backend)
    almond(root, "project", "generate")


def fixture_ide_workspace(args, *, named=False, repeated_exports=False):
    root = fixture_copy(args.work, "math workspace" if named else "math")
    work = root.parent
    windows = discover_profile_environment(args, read_manifest(DEFAULT_MANIFEST))
    project = Project.load(root)
    conan = project_conan(project)
    create_provider(conan, root, fixture_profiles(windows, work), work / "preseed-provider.log")
    manifest = root / "almond.toml"
    contents = manifest.read_text(encoding="utf-8")
    if repeated_exports:
        # Path and overwrite checks need two build configurations. The other IDE phases use the full fixture.
        start = contents.index("[profiles.release]")
        stop = contents.index("[targets.core]", start)
        contents = contents[:start] + contents[stop:]
    manifest.write_text(contents +
                        '\n[profiles.ide]\nmode = "release-debug-info"\ncppstd = 23\noptions = { shared = true, ffi = true }\n'
                        '\n[targets.ide-probe]\nkind = "executable"\nbazel_package = "consumers"\n'
                        'when.options = { ffi = true }\n'
                        'sources = ["consumers/ide_probe.cpp"]\nresources = ["consumers/runtime.txt"]\ndeps = ["ffi"]\n',
                        encoding="utf-8")
    if named:
        configure_named_launches(root)
    seed_bazel(args, root)
    shutil.copyfile(args.bzlmod_lock.resolve(), root / "MODULE.bazel.lock")
    os.environ["ALMOND_BAZEL_OUTPUT_ROOT"] = str(work / "b")
    almond(root, "project", "generate")
    almond(root, "deps", "lock", "create", "--offline")
    return root


def configure_named_launches(root):
    manifest = root / "almond.toml"
    current = manifest.read_text(encoding="utf-8").replace("schema = 1", "schema = 2", 1)
    manifest.write_text(current + '\n[launch.smoke]\ntarget = "ide-probe"\nworking_dir = "run data"\n'
                        'args = ["Almond Math", "\\\"quoted\\\"", "Ω", ""]\n'
                        '\n[launch.exit-code]\ntarget = "ide-probe"\nargs = ["--exit-code"]\n'
                        '\n[launch.minimal]\ntarget = "ide-probe"\n'
                        '\n[launch.library]\ntarget = "math"\n'
                        '\n[launch.missing-dir]\ntarget = "ide-probe"\nworking_dir = "absent"\n', encoding="utf-8")
    directory = root / "run data"
    directory.mkdir()
    (directory / "working.txt").write_text("selected working directory\n", encoding="utf-8")


def verify_launch_model(args):
    root = fixture_copy(args.work)
    manifest = root / "almond.toml"
    with manifest.open("a", encoding="utf-8") as stream:
        stream.write('\n[targets.ide-probe]\nkind = "executable"\nwhen.options = { ffi = true }\n'
                     'sources = ["consumers/ide_probe.cpp"]\n')
    configure_named_launches(root)
    for backend in ("xmake", "bazel"):
        project = Project.load(root, backend)
        launch = resolve_launch(project, "release-ffi", "minimal")
        assert launch.target == "ide-probe" and launch.directory == root and not launch.arguments
        cases = (("unknown", "Unknown launch", (), "release-ffi"),
                 ("smoke", "runnable target", (), "debug"),
                 ("library", "runnable target", (), "release-ffi"),
                 ("missing-dir", "does not exist", (), "release-ffi"),
                 ("smoke", "cannot be combined", ("--target", "ide-probe"), "release-ffi"))
        for name, message, manual, profile in cases:
            flags = ("--profile", profile, "--backend", backend, "--launch", name, *manual)
            result = almond(root, "build", "run", *flags, check=False)
            assert result.returncode and message in result.stderr, result.stderr
        for name, message, manual in (("unknown", "Unknown launch", ()), ("library", "runnable target", ()),
                                      ("missing-dir", "does not exist", ()),
                                      ("smoke", "excluded by --targets", ("--targets", "cpp-probe"))):
            result = almond(root, "ide", "generate", "visual-studio", "--launch", name, *manual, check=False)
            assert result.returncode and message in result.stderr, result.stderr
        assert not (root / "build").exists()
    saved = manifest.read_text(encoding="utf-8")
    manifest.write_text(saved.replace('working_dir = "run data"', 'working_dir = "../outside"'), encoding="utf-8")
    result = almond(root, "build", "run", "--launch", "smoke", check=False)
    assert result.returncode and "launch.smoke.working_dir" in result.stderr
    declaration = '\n[launch.smoke.env]\n'
    manifest.write_text(saved + declaration + 'Mixed_Case = "Привет \\\"% $ =\\\""\nEmpty = ""\n',
                        encoding="utf-8")
    assert load_model(root)["launch"]["smoke"]["env"] == {"MIXED_CASE": 'Привет "% $ ="', "EMPTY": ""}
    for fields, field in (("FLAG = true", "FLAG"), ('FLAG = "one"\nflag = "two"', "flag"),
                          ('"BAD=NAME" = "one"', "BAD=NAME"), ('runfiles_dir = "other"', "runfiles_dir"),
                          ('RUNFILES_MANIFEST_FILE = "other"', "RUNFILES_MANIFEST_FILE"),
                          ('RUNFILES_MANIFEST_ONLY = "1"', "RUNFILES_MANIFEST_ONLY")):
        manifest.write_text(saved + declaration + fields + "\n", encoding="utf-8")
        result = almond(root, "build", "run", "--launch", "smoke", check=False)
        assert result.returncode and f"launch.smoke.env.{field}" in result.stderr, result.stderr
        assert not (root / "build").exists()
    print(f"Verified launch validation before preparation in {root}")


def verify_named_ide(args):
    root = fixture_ide_workspace(args, named=True)
    work = root.parent
    launch_file = root / "run data/ide-result.txt"
    result = {}
    for backend in ("xmake", "bazel"):
        choose_ide_backend(root, backend)
        flags = ("--backend", backend, "--profile", "ide", "--offline")
        launch_file.unlink(missing_ok=True)
        almond(root, "build", "run", *flags, "--launch", "smoke")
        assert launch_file.read_text(encoding="utf-8").strip() == "Almond Math 42"
        assert almond(root, "build", "run", *flags, "--launch", "exit-code", check=False).returncode == 37
        report = json.loads(almond(root, "ide", "generate", "visual-studio", "--offline",
                                   "--launch", "smoke", "--solution-dir", ".").stdout)
        solution = Path(report["solution"])
        assert solution.parent == root and report["target"] == "ide-probe"
        assert set(report["profiles"]) == set(Project.load(root).profiles)
        projects = [line.split('"')[5] for line in solution.read_text(encoding="utf-8").splitlines()
                    if line.startswith("Project(") and ".vcxproj" in line]
        assert len(projects) > 1 and "ide-probe" in projects[0]
        for project in projects:
            path = (root / project).resolve()
            assert path.is_file() and path.is_relative_to(root / "build/rider")
        launch_data = (root / projects[0]).parents[2] / "launch.json"
        assert launch_data.is_file() and "ide" in json.loads(launch_data.read_text(encoding="utf-8"))["profiles"]
        launch_file.unlink()
        almond(root, "ide", "run", "--solution", solution, "--profile", "ide", "--offline")
        assert launch_file.read_text(encoding="utf-8").strip() == "Almond Math 42"
        inactive = almond(root, "ide", "run", "--solution", solution, "--profile", "debug", "--offline", check=False)
        assert inactive.returncode and "unavailable in profile debug" in inactive.stderr, inactive.stderr
        result[backend] = {"solution": str(solution), "project": str(root / projects[0]),
                           "working_directory": str(launch_file.parent), "args": ["Almond Math", '"quoted"', "Ω", ""],
                           "launch_config": report["profiles"]["ide"]["configuration"],
                           "inactive_config": report["profiles"]["debug"]["configuration"]}
    (work / "solutions.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Verified launch arguments, working directory, exit code and exported projects in {work}")


def verify_solution_exports(args):
    root = fixture_ide_workspace(args, named=True, repeated_exports=True)

    def generate(*options):
        report = almond(root, "ide", "generate", "visual-studio", "--offline", *options).stdout
        return Path(json.loads(report)["solution"])

    default = generate()
    assert default.is_relative_to(root / "build/rider/xmake")
    manifest = root / "almond.toml"
    with manifest.open("a", encoding="utf-8") as stream:
        stream.write('\n[ide]\nsolution_dir = "solutions"\n')
    almond(root, "project", "generate")
    for backend in ("xmake", "bazel"):
        choose_ide_backend(root, backend)
        flags = ("--launch", "smoke")
        by_manifest = generate(*flags)
        assert by_manifest.parent == root / "solutions"
        exported = generate(*flags, "--solution-dir", ".")
        assert exported.parent == root and exported.name == by_manifest.name
        original = exported.read_bytes()
        assert generate(*flags, "--solution-dir", ".") == exported
        assert exported.read_bytes() == original
        another_launch = generate("--launch", "exit-code", "--solution-dir", ".")
        filtered = generate(*flags, "--targets", "ide-probe", "cpp-probe", "--solution-dir", ".")
        assert len({exported, another_launch, filtered}) == 3
        assert set(read_projects(filtered)) == {"ide-probe", "cpp-probe"}
        assert exported.read_bytes() == original

        output = io.StringIO()
        with patch("almond_build.commands.cli_ide.launch_ide") as launch_ide, redirect_stdout(output):
            assert not almond_main(["--workspace", str(root), "ide", "open", "rider", "--offline", *flags,
                                    "--solution-dir", "."])
        assert Path(json.loads(output.getvalue())["solution"]) == exported
        assert launch_ide.call_args.args[1] == exported

        exported.write_text("user-owned solution\n", encoding="utf-8")
        failure = almond(root, "ide", "generate", "visual-studio", "--offline", *flags,
                         "--solution-dir", ".", check=False)
        assert failure.returncode and "user file already exists" in failure.stderr, failure.stderr
        assert exported.read_text(encoding="utf-8") == "user-owned solution\n"
        failure = almond(root, "ide", "generate", "visual-studio", *flags, "--solution-dir", "..", check=False)
        assert failure.returncode and "must stay inside the project" in failure.stderr, failure.stderr
    print(f"Verified default, manifest and explicit solution paths, IDE handoff and collision checks in {root}")


def verify_ide_workspace(args):
    root = fixture_ide_workspace(args)
    work = root.parent
    result = {}
    for backend in ("xmake", "bazel"):
        choose_ide_backend(root, backend)
        working_directory = root / f"launch-{backend}"
        working_directory.mkdir()
        (working_directory / "working.txt").write_text("selected working directory\n", encoding="utf-8")
        flags = ("--backend", backend, "--profile", "ide", "--offline")
        almond(root, "build", "project", *flags, "--target", "ide-probe")
        report = json.loads(almond(root, "ide", "generate", "visual-studio", "--offline",
                                   "--working-dir", working_directory, "--run-arg", "Almond Math").stdout)
        solution = Path(report["solution"])
        project, = [file for file in solution.parent.rglob("*.vcxproj") if file.stem.endswith("ide-probe")]
        result[backend] = {"solution": solution.as_posix(), "project": project.as_posix(),
                           "working_directory": working_directory.as_posix(),
                           "launch_config": report["profiles"]["ide"]["configuration"],
                           "inactive_config": report["profiles"]["debug"]["configuration"]}
    (work / "solutions.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Prepared both IDE solutions with shared + FFI, debug symbols and runtime data in {work}")


def verify_matrix(args):
    root = fixture_copy(args.work)
    work = root.parent
    windows = discover_profile_environment(args, read_manifest(DEFAULT_MANIFEST))
    project = Project.load(root)
    conan = project_conan(project)
    create_provider(conan, root, fixture_profiles(windows, work), work / "provider.log")
    seed_bazel(args, root)
    shutil.copyfile(args.bzlmod_lock.resolve(), root / "MODULE.bazel.lock")
    os.environ["ALMOND_BAZEL_OUTPUT_ROOT"] = str(work / "b")
    almond(root, "project", "generate")
    almond(root, "deps", "lock", "create", "--offline")
    locks = {name: (root / name).read_bytes() for name in ("conan.lock", "MODULE.bazel.lock")}
    paths = set()
    for profile, standard, shared, ffi in (
        ("release", 23, False, False), ("release-shared", 23, True, False),
        ("release-ffi", 23, False, True), ("release-shared-ffi", 23, True, True),
        ("debug", 20, False, False),
    ):
        graph = None
        for backend in ("xmake", "bazel"):
            flags = ("--backend", backend, "--profile", profile, "--offline")
            report = json.loads(almond(root, "deps", "sync", *flags).stdout)
            metadata = Path(report["metadata"])
            if metadata in paths:
                raise SetupError(f"Shared metadata directory for {backend}/{profile}.")
            paths.add(metadata)
            view = json.loads((metadata / "almond-managed.json").read_text(encoding="utf-8"))
            actual = view["configuration"]
            if actual["options"] != {"ffi": ffi, "shared": shared} or actual["cppstd"] != standard:
                raise SetupError(f"Unexpected effective configuration for {backend}/{profile}: {actual}.")
            if view["targets"]["math"]["kind"] != ("shared" if shared else "static"):
                raise SetupError(f"Incorrect library type for {backend}/{profile}.")
            interface = (view["graph"], (metadata / "almond-deps.json").read_bytes())
            if graph is not None and graph != interface:
                raise SetupError(f"Conan graph or interfaces disagree for {profile}.")
            graph = interface
            if ffi:
                almond(root, "build", "run", *flags, "--target", "c-probe")
            test = almond(root, "test", "run", *flags)
            (work / f"test-{backend}-{profile}.log").write_text(test.stdout + test.stderr, encoding="utf-8")
            if "cpp-probe" not in test.stdout or ("c-probe" in test.stdout) != ffi:
                raise SetupError(f"Expected C/C++ test selection for {backend}/{profile}: {test.stdout}.")
            if backend == "xmake":
                xmake = xmake_run(SimpleNamespace(root=root), metadata, "project",
                                  ("-k", "compile_commands", metadata / "db"))
                database = json.loads((metadata / "db/compile_commands.json").read_text(encoding="utf-8"))
                commands = " ".join(row.get("command") or " ".join(row["arguments"]) for row in database)
                if f"std:c++{standard}" not in commands:
                    raise SetupError(f"Xmake compiler did not receive C++{standard}: {xmake.stdout}")
            else:
                command = [args.bazel.resolve(), "--output_user_root=" + str(next(
                    (work / "b").glob(f"*/{report['configuration']['key'].rsplit('-', 1)[-1]}")
                ))]
                flags, native_env = bazel_settings(report["configuration"])
                native_env = {**os.environ, **native_env, "ALMOND_MANAGED_SELECTION": str(metadata / "almond-managed.json")}
                action = run_logged([*command, "aquery", "--lockfile_mode=error", "--features=-compiler_param_file", *flags,
                                     'mnemonic("CppCompile", deps(//consumers:cpp-probe))'],
                                    work / f"flags-{profile}.log", env=native_env, cwd=root)
                if f"/std:c++{standard}" not in action.stdout:
                    raise SetupError(f"Bazel compiler did not receive C++{standard} for {profile}.")
    if any((root / name).read_bytes() != data for name, data in locks.items()):
        raise SetupError("The qualification matrix changed a lock.")
    print(f"Verified four binary/FFI variants plus C++20 across Xmake and Bazel in {work}")


def verify_end_to_end(args):
    root = fixture_copy(args.work)
    work = root.parent
    windows = discover_profile_environment(args, read_manifest(DEFAULT_MANIFEST))
    project = Project.load(root)
    conan = project_conan(project)
    create_provider(conan, root, fixture_profiles(windows, work), work / "provider.log")
    seed_bazel(args, root)
    shutil.copyfile(args.bzlmod_lock.resolve(), root / "MODULE.bazel.lock")
    os.environ["ALMOND_BAZEL_OUTPUT_ROOT"] = str(work / "b")
    for extension in ("package-notes", "math-codegen", "bazel-codegen"):
        add_documented_extension(root, extension)
    fixture_calls_generated_offset(root)
    almond(root, "deps", "lock", "create", "--offline")
    lock = root / "conan.lock"
    original = lock.read_bytes()
    receipt = {}
    for backend in ("xmake", "bazel"):
        choose_ide_backend(root, backend)
        flags = ("--backend", backend, "--profile", "release-ffi", "--offline")
        configured = json.loads(almond(root, "deps", "sync", *flags).stdout)
        cli_test = almond(root, "test", "run", *flags)
        (work / f"cli-{backend}.log").write_text(cli_test.stdout + cli_test.stderr, encoding="utf-8")
        native = work / f"direct-{backend}"
        conan.run("install", root, *profiles(Path(configured["profiles"]["directory"])), "--no-remote",
                  "--lockfile", lock, "-of", native, log=work / f"conan-{backend}.log")
        selection, = native.rglob("almond-managed.json")
        if backend == "xmake":
            xmake = SimpleNamespace(root=root)
            xmake_run(xmake, selection.parent, "f")
            xmake_run(xmake, selection.parent, "build", ("-y",))
            for name in ("cpp-probe", "c-probe"):
                xmake_run(xmake, selection.parent, "run", (name,))
        else:
            options, native_env = bazel_settings(configured["configuration"])
            env = {**os.environ, **native_env, "ALMOND_MANAGED_SELECTION": str(selection)}
            run_logged([args.bazel.resolve(), f"--output_user_root={work / 'raw-b'}", "test",
                        "--lockfile_mode=error", *options, "//consumers:cpp-probe", "//consumers:c-probe"],
                       work / "native-bazel.log", cwd=root, env=env)
        ide = json.loads(almond(root, "ide", "generate", "visual-studio", "--offline", "--targets", "cpp-probe").stdout)
        if not Path(ide["solution"]).is_file():
            raise SetupError(f"The clean {backend} scenario did not generate a solution.")
        receipt[backend] = {"solution": ide["solution"], "native_preparation": str(selection.parent)}
    package = json.loads(almond(root, "package", "create", "--profile", "release-ffi", "--offline").stdout)
    graph = json.loads((Path(package["directory"]) / "graph.json").read_text(encoding="utf-8"))
    node = next(node for node in graph["graph"]["nodes"].values() if node.get("name") == "almond-math")
    if not (Path(node["package_folder"]) / "res/almond/package-notes/notes.txt").is_file():
        raise SetupError("The package from the clean scenario is missing the Conan extension output.")
    if lock.read_bytes() != original:
        raise SetupError("The clean build and packaging scenario changed the Conan lock.")
    receipt["package"] = package["reference"]
    (work / "qualification.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(f"Verified a clean managed workspace through CLI, both native builds, packaging and solutions in {work}")


def verify_ide_launch(args):
    work = args.work.resolve(strict=True)
    solutions = json.loads((work / "solutions.json").read_text(encoding="utf-8"))
    windows = discover_profile_environment(args, read_manifest(DEFAULT_MANIFEST))
    msbuild = Path(windows["msvc"]["installation"]) / "MSBuild/Current/Bin/amd64/MSBuild.exe"
    project_root = Path(next(iter(solutions.values()))["working_directory"]).parent
    source = (project_root / "consumers/ide_probe.cpp").read_text(encoding="utf-8").splitlines()
    line = next(number for number, text in enumerate(source, 1) if "const auto result" in text)
    for backend, row in solutions.items():
        launch_config = row.get("launch_config", "ide")
        if "inactive_config" in row:
            run_logged([msbuild, row["project"], "/nologo", f"/p:Configuration={row['inactive_config']}",
                        "/p:Platform=x64", "/p:DesignTimeBuild=true", "/t:GetClCommandLines"],
                       work / f"design-time-{backend}.log")
        result = run_logged([msbuild, row["project"], "/nologo", f"/p:Configuration={launch_config}", "/p:Platform=x64",
                             "-getProperty:LocalDebuggerCommand,LocalDebuggerWorkingDirectory,"
                             "LocalDebuggerCommandArguments,LocalDebuggerEnvironment"], None)
        settings = json.loads(result.stdout)["Properties"]
        report = work / f"launch-{backend}.json"
        report.write_text(json.dumps({key: value for key, value in settings.items()
                                      if key != "LocalDebuggerEnvironment"}, indent=2), encoding="utf-8")
        artifact = Path(settings["LocalDebuggerCommand"])
        cwd = Path(settings["LocalDebuggerWorkingDirectory"])
        argv = row.get("args", ["Almond Math"])
        if settings["LocalDebuggerCommandArguments"] != subprocess.list2cmdline(argv):
            raise SetupError(f"The {backend} solution lost the configured startup argument.")
        if cwd != Path(row["working_directory"]):
            raise SetupError(f"The {backend} solution lost the configured working directory.")
        environment = dict(os.environ)
        for value in settings["LocalDebuggerEnvironment"].splitlines():
            name, equals, content = value.partition("=")
            if equals:
                environment[name] = content
        probe = cwd / "ide-result.txt"
        probe.unlink(missing_ok=True)
        run_logged([artifact, *argv], work / f"run-{backend}.log", env=environment, cwd=cwd)
        if probe.read_text(encoding="utf-8").strip() != "Almond Math 42":
            raise SetupError(f"The {backend} executable did not receive its arguments, working directory and DLLs.")
        if args.debugger is None:
            continue
        probe.unlink()
        environment["PATH"] = os.pathsep.join((sys.base_prefix, environment.get("PATH", "")))
        # LLDB's startup argument conversion on Windows can strip literal quotes.
        launch = "process launch -- " + " ".join(shlex.quote(argument) for argument in argv)
        debug = run_logged(
            [args.debugger.resolve(), "--batch", "--file", artifact,
             "-o", f"breakpoint set --file ide_probe.cpp --line {line}",
             "-o", launch, "-o", "frame info", "-o", "continue"],
            work / f"debug-{backend}.log", env=environment, cwd=cwd,
        )
        if "stop reason = breakpoint" not in debug.stdout or "ide_probe.cpp:" not in debug.stdout:
            raise SetupError(f"The Windows debugger did not resolve a source breakpoint for {backend}.")
        if probe.read_text(encoding="utf-8").strip() != "Almond Math 42":
            raise SetupError(f"The debug launch from the {backend} solution did not finish normally.")
    detail = " and source breakpoints with LLDB" if args.debugger else ""
    print(f"Verified both launches with runtime properties from the generated solutions{detail} in {work}")


def verify_ide_regeneration(args):
    work = args.work.resolve(strict=True)
    root = work / "math"
    reports = json.loads((work / "solutions.json").read_text(encoding="utf-8"))
    os.environ["ALMOND_BAZEL_OUTPUT_ROOT"] = str(work / "b")
    manifest = root / "almond.toml"
    namespace = {"m": "http://schemas.microsoft.com/developer/msbuild/2003"}
    tracked = {}
    for backend, row in reports.items():
        project = Path(row["project"])
        guid = xml.parse(project).findtext(".//m:ProjectGuid", namespaces=namespace)
        if not guid:
            raise SetupError(f"Missing identity for {project}.")
        user = Path(str(project) + ".user")
        if user.exists():
            raise SetupError(f"Use a fresh IDE fixture for regeneration: {user}.")
        data = (
            '<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003">\n'
            "<PropertyGroup><LocalDebuggerCommandArguments>local argument</LocalDebuggerCommandArguments>"
            "</PropertyGroup>\n</Project>\n"
        ).encode()
        user.write_bytes(data)
        tracked[backend] = (project, guid, user, data)
    original = manifest.read_text(encoding="utf-8")
    manifest.write_text(original + '\n[targets.another-probe]\nkind = "test"\nbazel_package = "consumers"\n'
                        'sources = ["consumers/check.cpp"]\ndeps = ["math"]\n', encoding="utf-8")
    almond(root, "project", "generate")
    for backend, (project, guid, user, data) in tracked.items():
        choose_ide_backend(root, backend)
        result = json.loads(almond(root, "ide", "generate", "visual-studio", "--offline").stdout)
        solution = Path(result["solution"])
        if str(solution.as_posix()) != reports[backend]["solution"] or "another-probe" not in (
            solution.read_text(encoding="utf-8")
        ):
            raise SetupError(f"Regeneration moved the {backend} solution or omitted the new target.")
        if xml.parse(project).findtext(".//m:ProjectGuid", namespaces=namespace) != guid or user.read_bytes() != data:
            raise SetupError(f"Regeneration changed the {backend} project ID or local debugger settings.")
    print(f"Verified stable solution paths, target GUIDs and local settings during regeneration in {work}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--bazel", type=Path)
    parser.add_argument("--almond", type=Path)
    parser.add_argument("--bazel-repository-cache", type=Path)
    parser.add_argument("--bazel-install-base", type=Path,
                        help="Share the extracted Bazel installation between isolated qualification workspaces.")
    parser.add_argument("--bzlmod-lock", type=Path)
    parser.add_argument("--packages-from", type=Path)
    parser.add_argument("--debugger", type=Path)
    parser.add_argument("--extension-layout", choices=("legacy", "nested"), default="legacy",
                        help="Extension declaration to exercise in the backend extension phases.")
    checks = {"sources": verify_sources, "model": verify_model, "profiles": verify_profile_modes,
              "docs": verify_documentation,
              "generate": verify_generation, "recipe": verify_recipe, "local-settings": verify_local_settings,
              "toolchain-settings": verify_toolchain_settings, "xmake": verify_xmake,
              "bazel": verify_bazel, "bazel-drift": verify_bazel_drift, "native-drift": verify_native_drift,
              "migration": verify_migration, "bazel-ownership": verify_bazel_ownership,
              "prepare": verify_preparation, "wheel": verify_cli_wheel, "dependency-locks": verify_dependency_locks,
              "conan-extension": verify_conan_extension, "xmake-extension": verify_xmake_extension,
              "bazel-extension": verify_bazel_extension, "extension-identity": verify_extension_identity,
              "packaging": verify_packaging,
              "package-consumers": verify_package_consumers, "ide-workspace": verify_ide_workspace,
              "matrix": verify_matrix, "end-to-end": verify_end_to_end,
              "launch-model": verify_launch_model, "named-ide": verify_named_ide, "solution-exports": verify_solution_exports,
              "ide-launch": verify_ide_launch, "ide-regeneration": verify_ide_regeneration}
    parser.add_argument("--phase", choices=tuple(checks), default="sources")
    args = parser.parse_args()
    checks[args.phase](args)


if __name__ == "__main__":
    main()
