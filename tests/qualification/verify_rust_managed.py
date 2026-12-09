"""Exercise the Rust CLI with Lua, Conan, Xmake, and both MSBuild solution formats."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree

from verify_cli import ROOT, call, write_package
from verify_cli_migration import solution_projects


FIXTURES = Path(__file__).parent / "fixtures" / "cli-migration"
ARGUMENTS = ("two words", "", "-flag", 'quote"x', "✓")
APP = r'''
#include "core/api.hpp"
#include <winsock2.h>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <string_view>

int wmain(int argc, wchar_t **argv) {
    WSADATA data{};
    if (WSAStartup(MAKEWORD(2, 2), &data) != 0) return 3;
    WSACleanup();
    const std::wstring_view expected[] = {L"two words", L"", L"-flag", L"quote\"x", L"\u2713"};
    if (argc != 6 || almond_cli_fixture() != 42) return 4;
    for (int i = 1; i < argc; ++i) {
        if (expected[i - 1] != argv[i]) return 5;
    }
    if (const char* marker = std::getenv("ALMOND_LAUNCH_MARKER")) {
        if (std::string_view(marker) != "fixture" ||
            std::filesystem::current_path().filename() != "config & notes") return 6;
        std::puts("almond fixture launch verified");
    }
    std::puts("almond fixture argv verified");
    return 0;
}
'''
EXTERNAL_GUID = "{4386F8AB-7018-4CF6-9E1E-83BDAD19601B}"
ACTIVE_GUID = "{083F3BE6-AE32-4FCD-ACF4-55F33CF67CF3}"
EXTERNAL_PROJECT = f'''<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003" DefaultTargets="Build">
  <ItemGroup Label="ProjectConfigurations">
    <ProjectConfiguration Include="Debug|x64">
      <Configuration>Debug</Configuration><Platform>x64</Platform>
    </ProjectConfiguration>
  </ItemGroup>
  <PropertyGroup Label="Globals"><ProjectGuid>{EXTERNAL_GUID}</ProjectGuid></PropertyGroup>
  <Target Name="Build"><Error Text="A disabled project was built" /></Target>
  <Target Name="Rebuild" DependsOnTargets="Build" />
  <Target Name="Clean" DependsOnTargets="Build" />
</Project>
'''


def export_recipes(work, root, conan, env):
    package = write_package(work, "1.0", 42)
    with (package / "conanfile.py").open("a", encoding="utf-8") as source:
        source.write(
            '\n    options = {"with_marker": [True, False]}\n'
            '    default_options = {"with_marker": False}\n'
            '    def package_info(self):\n'
            '        self.cpp_info.components["api"].includedirs = ["include"]\n'
            '        if self.options.with_marker:\n'
            '            self.cpp_info.components["api"].defines = ["ALMOND_DEP_MARKER=1"]\n'
        )
    generator = work / "generator"
    generator.mkdir()
    (generator / "conanfile.py").write_text(
        'from conan import ConanFile\n'
        'class Generator(ConanFile):\n'
        '    name = "almond-cli-generator"\n'
        '    version = "1.0"\n'
        '    package_type = "application"\n'
        '    def package_info(self):\n'
        '        self.buildenv_info.define("ALMOND_FIXTURE_TOOL", "present")\n',
        encoding="utf-8",
    )
    for recipe in (package, generator):
        call([conan, "export", recipe, "--no-remote"], root, env, work / f"export-{recipe.name}.log")


def create_workspace(work, compiler, dependency_file):
    root = work / "w"
    (root / "src/empty").mkdir(parents=True)
    (root / "include/core").mkdir(parents=True)
    (root / "config & notes").mkdir()
    (root / "src/main.cpp").write_text(APP, encoding="utf-8")
    (root / "include/core/api.hpp").write_text('#pragma once\n#include "almond_cli_fixture.hpp"\n', encoding="utf-8")
    (root / "config & notes/custom.lua").write_text("-- Workspace configuration.\n", encoding="utf-8")
    (root / "config & notes/inspect.vcxproj").write_text(EXTERNAL_PROJECT, encoding="utf-8")
    (root / "config & notes/active.vcxproj").write_text(
        EXTERNAL_PROJECT.replace(EXTERNAL_GUID, ACTIVE_GUID).replace(
            '<Error Text="A disabled project was built" />',
            '<Touch Files="$(MSBuildThisFileDirectory)active.stamp" AlwaysCreate="true" />',
        ), encoding="utf-8",
    )
    lua = (FIXTURES / "managed/almond.lua").read_text(encoding="utf-8")
    lua = lua.replace('defaultprofile "release"', 'defaultprofile "release"\n    solutionitems { "config & notes/custom.lua" }')
    lua = lua.replace('    solutionitems', '''    solutiondir "IDE export & check"
    ideproject("Inspect", "config & notes/inspect.vcxproj", { group = "Tools/External" })
    ideproject("Active", "config & notes/active.vcxproj", { group = "Tools/External", build = true })
    solutionitems''')
    lua = lua.replace('files { "src/*.cpp" }', 'files { "src/*.cpp", "src/empty/**.cpp" }')
    lua = lua.replace('project "app"', 'project "app"\n    projectgroup "Code/Apps"')
    lua = lua.replace('project "core"', 'project "core"\n    projectgroup "Code"\n    buildinide(false)')
    if dependency_file:
        lua = lua.split('local version = env(')[0]
        lua = lua.replace('    backend "xmake"', '    backend "xmake"\n    dependencyfile "almond-deps.toml"')
        (root / "almond-deps.toml").write_text('''[[host]]
reference = "almond-cli-fixture/1.0"
bindings = [{ target = "core", component = "api", visibility = "public" }]
options = { with_marker = "True" }

[[build]]
reference = "almond-cli-generator/1.0"
''', encoding="utf-8")
    lua += r'''
launch "verify"
    launch_target "app"
    working_directory "config & notes"
    arguments { "two words", "", "-flag", "quote\"x", "✓" }
    environment { ALMOND_LAUNCH_MARKER = "fixture" }
'''
    for profile in ("debug", "release"):
        lua = lua.replace(f'\nprofile "{profile}"\n', f'\nprofile "{profile}"\n    compiler "{compiler}"\n')
    (root / "almond.lua").write_text(lua, encoding="utf-8")
    return root


def ide_environment(env):
    removed = {"CONAN_HOME", "ALMOND_CONAN_PATH", "ALMOND_XMAKE_PATH", "ALMOND_CLANG_CL_PATH", "ALMOND_VS_ROOT"}
    system_root = next(value for key, value in env.items() if key.upper() == "SYSTEMROOT")
    return {**{key: value for key, value in env.items() if key.upper() not in removed},
            "PATH": str(Path(system_root) / "System32")}


def verify(args):
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    root = create_workspace(work, args.compiler, args.dependency_file)
    exe = args.almond.resolve()
    env = {**os.environ, "CONAN_HOME": str(work / "h"), "ALMOND_CONAN_PATH": str(args.conan.resolve()),
           "ALMOND_XMAKE_PATH": str(args.xmake.resolve()), "PYTHONUTF8": "1"}
    env.pop("ALMOND_FIXTURE_VERSION", None)
    export_recipes(work, root, args.conan.resolve(), env)

    def almond(label, *arguments):
        output = call([exe, "--workspace", root, *arguments], root, env, work / f"{label}.log")
        return json.loads(output)

    def rejected(label, *arguments):
        result = subprocess.run(
            [exe, "--workspace", root, "--format", "json", *arguments],
            cwd=root, env=env, capture_output=True, check=False,
        )
        (work / f"{label}.log").write_bytes(result.stdout + result.stderr)
        assert result.returncode == 1, (label, result.returncode, result.stdout, result.stderr)
        return json.loads(result.stdout)

    cold_check = rejected("cold-generate-check", "project", "generate", "--check")
    assert cold_check["diagnostic_code"] == "ALMOND-MANAGED-STALE" and not cold_check["result"]["ready"]
    assert not (root / "build").exists()
    report = {"version": call([exe, "--version"], work, env, work / "version.log").strip(),
              "compiler": args.compiler, "profiles": {}, "solution": {}}
    lock = root / "conan.lock"
    for profile in ("debug", "release"):
        built = almond(f"build-{profile}", "build", "--profile", profile, "--target", "app", "--offline", "--build-missing")
        ran = almond(f"run-{profile}", "build", "run", "--profile", profile, "--target", "app", "--offline", "--", *ARGUMENTS)
        assert not built["conan"]["reused"] and ran["conan"]["reused"]
        assert "almond fixture argv verified" in Path(ran["output"]["stdout"]).read_text(encoding="utf-8")
        graph = json.loads(Path(built["conan"]["graph"]).read_text(encoding="utf-8"))["graph"]["nodes"].values()
        contexts = {row["name"]: row["context"] for row in graph}
        assert contexts["almond-cli-fixture"] == "host" and contexts["almond-cli-generator"] == "build"
        marker = next(row["options"]["with_marker"] for row in graph if row["name"] == "almond-cli-fixture")
        assert marker == ("True" if args.dependency_file else "False")
        report["profiles"][profile] = {"build": built, "run": ran, "contexts": contexts}
    lock_bytes = lock.read_bytes()
    assert almond("prepared-check", "project", "generate", "--check")["ready"]
    app = root / "build/almond/xmake/profile-debug/artifacts/bin/app.exe"
    tool = almond("tool-run", "tool", "run", app, "--", *ARGUMENTS)
    assert "almond fixture argv verified" in Path(tool["stdout"]).read_text(encoding="utf-8")
    launch = almond("launch", "build", "run", "--profile", "debug", "--launch", "verify", "--offline")
    assert "almond fixture launch verified" in Path(launch["output"]["stdout"]).read_text(encoding="utf-8")

    guids = None
    solution_dir = "IDE export & check"
    database = root / solution_dir / "compile_commands.json"
    solution_items = {"almond.lua", "custom.lua"}
    if args.dependency_file:
        solution_items.add("almond-deps.toml")
    for fmt in ("sln", "slnx"):
        command = ("--xmake-path", args.xmake.resolve(), "ide", "generate", "visual-studio", "--offline",
                   "--solution-format", fmt, "--database", database, "--launch", "verify")
        generated = almond(f"generate-{fmt}", *command)
        solution = Path(generated["solution"])
        tool_invocations = set((root / "build/almond/logs").iterdir())
        same = almond(f"unchanged-{fmt}", *command)
        assert same["changed_outputs"] == 0 and all(row["reused"] for row in same["profiles"].values())
        assert same["cache"] == "inputs-match" and same["timing_ms"]["metadata"] == 0
        assert set((root / "build/almond/logs").iterdir()) == tool_invocations
        assert solution.parent == root / solution_dir
        ide_run = almond(f"ide-run-{fmt}", "ide", "run", "--solution", solution, "--profile", "debug", "--offline")
        assert "almond fixture launch verified" in Path(ide_run["launch"]["output"]["stdout"]).read_text(encoding="utf-8")
        if fmt == "sln":
            guids = solution_projects(solution)
            assert guids.pop("Refresh Solution")
            assert {"app", "core", "Inspect", "Active"} == guids.keys()
            assert guids["Inspect"] == EXTERNAL_GUID
            contents = solution.read_text(encoding="utf-8")
            assert "config & notes\\custom.lua" in contents
            assert "GlobalSection(NestedProjects)" in contents
            assert f"{EXTERNAL_GUID}.release|x64.ActiveCfg = Debug|x64" in contents
            assert f"{EXTERNAL_GUID}.debug|x64.Build.0" not in contents
            assert f"{ACTIVE_GUID}.debug|x64.Build.0 = Debug|x64" in contents
            assert f"{ACTIVE_GUID}.release|x64.Build.0" not in contents
        else:
            xml = ElementTree.parse(solution)
            ids = {row.attrib["DisplayName"]: "{" + row.attrib["Id"] + "}" for row in xml.findall(".//Project")}
            assert ids.pop("Refresh Solution")
            assert ids == guids
            assert {Path(row.attrib["Path"]).name for row in xml.findall("./Folder/File")} == solution_items
            external = xml.find("./Folder[@Name='/Tools/External/']/Project[@DisplayName='Inspect']")
            assert external.find("./Build").attrib["Project"] == "false"
            assert external.find("./BuildType[@Solution='release|x64']").attrib["Project"] == "Debug"
            active = xml.find("./Folder[@Name='/Tools/External/']/Project[@DisplayName='Active']")
            assert active.find("./Build[@Solution='release|x64']").attrib["Project"] == "false"
        marker_path = root / "config & notes/active.stamp"
        marker_path.unlink(missing_ok=True)
        for action in ("Build", "Rebuild", "Clean"):
            call([args.msbuild.resolve(), solution, "-nologo", f"-target:{action}", "-p:Configuration=debug", "-p:Platform=x64"],
                 root, ide_environment(env), work / f"msbuild-{fmt}-{action.lower()}.log")
            assert app.is_file() == (action != "Clean"), (fmt, action, app)
            assert marker_path.is_file(), (fmt, action, marker_path)
        marker_path.unlink()
        call([args.msbuild.resolve(), solution, "-nologo", "-target:Build", "-p:Configuration=release", "-p:Platform=x64"],
             root, ide_environment(env), work / f"msbuild-{fmt}-release.log")
        assert not marker_path.exists(), (fmt, "release", marker_path)
        report["solution"][fmt] = {"generated": generated, "reused": same, "msbuild": ["Build", "Rebuild", "Clean"]}

    ns = {"ms": "http://schemas.microsoft.com/developer/msbuild/2003"}
    project = Path(report["solution"]["sln"]["generated"]["project_files"]["app"])
    debugger = ElementTree.parse(str(project) + ".almond.props")
    assert {node.text for node in debugger.findall(".//ms:NMakeAdditionalOptions", ns)} == {
        "/std:c++20", "/std:c++latest",
    }
    assert {node.text for node in debugger.findall(".//ms:ClCompile/ms:LanguageStandard", ns)} == {
        "stdcpp20", "stdcpp23",
    }
    assert all(Path(node.text) == root / "config & notes"
               for node in debugger.findall(".//ms:LocalDebuggerWorkingDirectory", ns))
    assert {node.text.splitlines()[0] for node in debugger.findall(".//ms:LocalDebuggerEnvironment", ns)} == {
        "ALMOND_LAUNCH_MARKER=fixture",
    }
    assert {node.text for node in debugger.findall(".//ms:LocalDebuggerCommandArguments", ns)} == {
        '"two words" "" "-flag" "quote\\"x" "✓"',
    }
    rider = almond("generate-rider", "ide", "generate", "rider", "--solution-dir", "Rider export",
                   "--offline", "--launch", "verify")
    configs = [ElementTree.parse(path).find("configuration")
               for path in (Path(rider["solution"]).parent / ".run").glob("almond-*.run.xml")]
    [rider_launch] = [config for config in configs if config.attrib["name"] == "Almond app - verify"]
    profiles = {node.find("./option[@name='CONFIGURATION']").attrib["value"]: node
                for node in rider_launch if node.tag.startswith("configuration_")}
    assert set(profiles) == {
        "debug", "release",
    }
    for profile, config in profiles.items():
        assert config.find(".//env[@name='ALMOND_LAUNCH_MARKER']").attrib["value"] == "fixture"
        path = config.find(".//env[@name='Path']").attrib["value"]
        assert f"profile-{profile}" in path and path.endswith("$Path$")
    [refresh_run] = [config for config in configs if config.attrib["name"] == "Refresh Solution (sln)"]
    assert refresh_run.find(".//option[@name='PROGRAM_PARAMETERS']").attrib["value"] == (
        f'--workspace "{root}" ide refresh --request {rider["request"]}'
    )
    assert refresh_run.find("./method/option") is None
    assert {node.attrib["value"] for node in refresh_run.findall(".//option[@name='CONFIGURATION']")} == set(profiles)
    assert Path(rider["refresh_project"]).stem == "Refresh Solution"
    external_path = root / "config & notes/inspect.vcxproj"
    assert external_path.read_text(encoding="utf-8") == EXTERNAL_PROJECT
    assert not external_path.with_suffix(".vcxproj.filters").exists()
    if args.dependency_file:
        assert "ALMOND_DEP_MARKER=1" in Path(str(project) + ".almond.props").read_text(encoding="utf-8")
    filters = ElementTree.parse(str(project) + ".filters")
    assert "src\\empty" in {item.attrib["Include"] for item in filters.findall(".//ms:Filter[@Include]", ns)}
    source = root / "src/new.cpp"
    source.write_text("int new_source() { return 7; }\n", encoding="utf-8")
    refresh = Path(report["solution"]["sln"]["generated"]["refresh_project"])
    call([args.msbuild.resolve(), refresh, "-nologo", "-target:Build", "-p:Configuration=debug", "-p:Platform=x64"],
         root, ide_environment(env), work / "msbuild-refresh.log")
    assert "If the project tree still shows old files, reopen the solution." in (
        work / "msbuild-refresh.log"
    ).read_text(encoding="utf-8")
    assert "new.cpp" in project.read_text(encoding="utf-8")
    assert any(Path(entry["file"]).name == "new.cpp" for entry in json.loads(database.read_text(encoding="utf-8")))
    renamed = source.with_name("renamed.cpp")
    source.rename(renamed)
    almond("rename-source", "ide", "refresh", "--request", report["solution"]["sln"]["generated"]["request"])
    assert "renamed.cpp" in project.read_text(encoding="utf-8") and "new.cpp" not in project.read_text(encoding="utf-8")
    renamed.unlink()
    almond("remove-source", "ide", "refresh", "--request", report["solution"]["sln"]["generated"]["request"])
    assert "renamed.cpp" not in project.read_text(encoding="utf-8")
    assert all(Path(entry["file"]).name not in {source.name, renamed.name}
               for entry in json.loads(database.read_text(encoding="utf-8")))
    manifest = root / "almond.lua"
    original_lua = manifest.read_text(encoding="utf-8")
    managed_outputs = [
        root / "build/almond/xmake" / f"profile-{profile}" / filename
        for profile in ("debug", "release")
        for filename in ("xmake.lua", "conanfile.txt", "host.profile", "build.profile", "conan-graph.json",
                         "conan-inputs.blake3", "managed-inputs.blake3", "managed-inventory.json")
    ]

    def capture(paths):
        return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}

    baseline = capture([*managed_outputs, lock, project, database])
    manifest.write_text(original_lua + "\n-- comment-only edit\n", encoding="utf-8")
    same = almond("comment-only-refresh", "ide", "refresh", "--request", report["solution"]["sln"]["generated"]["request"])
    assert same["changed_outputs"] == 0 and capture(baseline) == baseline
    manifest.write_text(original_lua.replace('cppstd(23)', 'cppstd(20)'), encoding="utf-8")
    stale = rejected("stale-profile-check", "project", "generate", "--check", "--profile", "release")
    assert stale["diagnostic_code"] == "ALMOND-MANAGED-STALE" and capture(baseline) == baseline
    almond("compatible-profile-refresh", "ide", "refresh", "--request", report["solution"]["sln"]["generated"]["request"])
    assert almond("updated-profile-check", "project", "generate", "--check")["ready"]
    assert lock.read_bytes() == lock_bytes

    recipe = write_package(work, "2.0", 44)
    call([args.conan.resolve(), "export", recipe, "--no-remote"], root, env, work / "stale-export.log")
    owner = root / "almond-deps.toml" if args.dependency_file else manifest
    current = owner.read_text(encoding="utf-8")
    owner.write_text(current.replace("almond-cli-fixture/1.0", "almond-cli-fixture/2.0")
                     if args.dependency_file else current.replace('or "1.0"', 'or "2.0"'), encoding="utf-8")
    before_stale = capture([*managed_outputs, lock, project, database])
    failed = rejected("stale-lock-refresh", "ide", "refresh", "--request", report["solution"]["sln"]["generated"]["request"])
    assert capture(before_stale) == before_stale
    assert failed["diagnostic_code"] in {"ALMOND-PROCESS-EXIT", "ALMOND-CONAN-LOCK-STALE"}
    assert "lockfile" in Path(failed["artifacts"]["stderr"]).read_text(encoding="utf-8").lower()
    owner.write_text(current, encoding="utf-8")
    script = managed_outputs[0]
    original_script = script.read_bytes()
    edit = original_script + b"\n-- manual edit"
    script.write_bytes(edit)
    conflict = rejected("managed-edit-conflict", "build", "--profile", "debug", "--target", "app", "--offline")
    assert "managed file was edited" in conflict["diagnostic"] and script.read_bytes() == edit
    script.write_bytes(original_script)
    assert almond("restored-check", "project", "generate", "--check")["ready"]
    selection = almond("query", "ide", "generate", "visual-studio", "--offline",
                       "--solution-dir", "Query export", "--target-query", "kind=executable,group=Code/**",
                       "--profile", "debug")
    assert selection["selected_targets"] == ["app"] and "core" in selection["project_files"]
    assert Path(selection["project_files"]["app"]) != project
    assert "release|x64" in project.read_text(encoding="utf-8")
    command = [exe, "--workspace", root, "ide", "generate", "visual-studio", "--offline",
               "--solution-dir", "Concurrent", "--solution-format", "slnx"]
    with subprocess.Popen(command, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as first:
        with subprocess.Popen(command, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as second:
            results = []
            for child in (first, second):
                out, err = child.communicate()
                assert child.returncode == 0, err.decode(encoding="utf-8", errors="replace")
                results.append(json.loads(out))
    assert sorted(row["changed_outputs"] > 0 for row in results) == [False, True]
    moved = work / "r"
    shutil.copytree(root, moved, ignore=shutil.ignore_patterns("build", solution_dir, "Query export", "Concurrent"))
    output = call([exe, "--workspace", moved, "ide", "generate", "visual-studio", "--offline",
                   "--solution-dir", "Relocated", "--solution-format", "sln"], moved, env, work / "relocated.log")
    moved_solution = Path(json.loads(output)["solution"])
    moved_guids = solution_projects(moved_solution)
    assert moved_guids.pop("Refresh Solution")
    assert moved_guids == guids
    assert str(root) not in moved_solution.read_text(encoding="utf-8")
    assert lock.read_bytes() == lock_bytes
    report["lock_sha256"] = hashlib.sha256(lock_bytes).hexdigest()
    report["project_guids"] = guids
    report["launch"] = launch
    report["files"] = {"empty_filter": "src\\empty", "added": source.name, "renamed_and_removed": renamed.name}
    report["concurrent_exports"] = results
    report["moved_solution"] = str(moved_solution)
    (work / "contract.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return work / "contract.json"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--almond", type=Path, default=ROOT / "target/debug/almond.exe")
    parser.add_argument("--conan", type=Path, default=ROOT / ".venv/Scripts/conan.exe")
    parser.add_argument("--xmake", type=Path, default=shutil.which("xmake.exe"))
    parser.add_argument("--msbuild", required=True, type=Path)
    parser.add_argument("--compiler", choices=("msvc", "clang-cl"), default="msvc")
    parser.add_argument("--dependency-file", action="store_true")
    arguments = parser.parse_args()
    if arguments.xmake is None:
        parser.error("--xmake is required when xmake.exe is absent from PATH")
    print(verify(arguments))


if __name__ == "__main__":
    main()
