"""Exercise the Rust CLI with hand-written Conan and Xmake definitions on Windows."""

import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path
from xml.etree import ElementTree

from verify_cli import ROOT, call
from verify_cli_migration import solution_projects
from verify_rust_managed import APP, ARGUMENTS, export_recipes, ide_environment


XMAKE = '''
set_project("native-qualification")
add_rules("mode.debug", "mode.release", "mode.releasedbg")

option("almond_conan_dir")
option_end()

local metadata = get_config("almond_conan_dir")
if metadata then
    includes(path.join(metadata, "almond-conan.lua"))
end

target("core")
    set_kind("static")
    add_rules("almond.conan")
    add_files("src/core.cpp")
target_end()

target("native-app")
    set_kind("binary")
    add_rules("almond.conan")
    set_values("almond.conan.components", "almond-cli-fixture::api")
    add_files("src/main.cpp")
    add_headerfiles("include/core/api.hpp")
    add_includedirs("include")
    add_deps("core")
    add_syslinks("ws2_32")
    on_load(function ()
        assert(os.getenv("ALMOND_FIXTURE_TOOL") == "present", "Conan build context was not activated")
    end)
target_end()
'''
RECIPE = '''
from conan import ConanFile


class NativeFixture(ConanFile):
    name = "native-qualification"
    version = "0.1.0"
    settings = "os", "arch", "compiler", "build_type"
    python_requires = "almond-build/0.1.0"

    def requirements(self):
        self.requires("almond-cli-fixture/1.0")

    def build_requirements(self):
        self.tool_requires("almond-cli-generator/1.0")

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("almond-cli-fixture::api",)).generate()
'''

CODEGEN = '''
rule("native.qualification.codegen")
    after_build(function (target)
        local output = path.join(os.projectdir(), "build/generated/metadata.hpp")
        os.mkdir(path.directory(output))
        io.writefile(output, "#pragma once\\n")
    end)
rule_end()
'''


def workspace(work, compiler, *, codegen=False):
    root = work / "w"
    (root / "src").mkdir(parents=True)
    (root / "include/core").mkdir(parents=True)
    (root / "src/main.cpp").write_text(APP.replace("int wmain", "int native_core();\nint wmain").replace(
        "almond_cli_fixture() != 42", "almond_cli_fixture() != 42 || native_core() != 11"), encoding="utf-8")
    (root / "src/core.cpp").write_text("int native_core() { return 11; }\n", encoding="utf-8")
    (root / "include/core/api.hpp").write_text('#pragma once\n#include "almond_cli_fixture.hpp"\n', encoding="utf-8")
    xmake = XMAKE
    if codegen:
        xmake = CODEGEN + xmake.replace(
            'target("core")\n    set_kind("static")',
            'target("core")\n    set_kind("static")\n    add_rules("native.qualification.codegen")'
            '\n    add_headerfiles("build/generated/metadata.hpp")',
        )
    (root / "xmake.lua").write_text(xmake, encoding="utf-8")
    (root / "conanfile.py").write_text(RECIPE, encoding="utf-8")
    (root / "almond.lua").write_text(
        'workspace "native-qualification"\n    native()\n    backend "xmake"\n'
        f'profile "debug"\n    compiler "{compiler}"\n'
        f'profile "release"\n    compiler "{compiler}"\n    cppstd(23)\n', encoding="utf-8",
    )
    return root


def verify(args):
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    root = workspace(work, args.compiler, codegen=args.vsxmake)
    protected = {file: file.read_bytes() for file in root.rglob("*") if file.is_file()}
    env = {**os.environ, "CONAN_HOME": str(work / "h"), "ALMOND_CONAN_PATH": str(args.conan.resolve()),
           "ALMOND_XMAKE_PATH": str(args.xmake.resolve()), "PYTHONUTF8": "1"}
    env.pop("ALMOND_FIXTURE_TOOL", None)
    export_recipes(work, root, args.conan.resolve(), env)

    def almond(label, *arguments):
        return json.loads(call([args.almond.resolve(), "--workspace", root, *arguments], root, env, work / f"{label}.log"))

    runs = {}
    lock_bytes = None
    for profile in ("debug", "release"):
        built = almond(f"build-{profile}", "build", "--profile", profile, "--target", "native-app", "--offline", "--build-missing")
        if lock_bytes is None:
            lock_bytes = (root / "conan.lock").read_bytes()
        ran = almond(f"run-{profile}", "build", "run", "--profile", profile, "--target", "native-app", "--offline", "--", *ARGUMENTS)
        assert ran["conan"]["reused"]
        rows = {row["name"]: row for row in built["resolved_native_targets"]}
        assert set(rows) == {"native-app", "core"}
        assert rows["native-app"]["dependencies"] == ["core"]
        assert "ws2_32" in rows["native-app"]["system_links"]
        assert rows["native-app"]["conan_components"] == ["almond-cli-fixture::api"]
        assert [Path(path).name for path in rows["native-app"]["sources"]] == ["main.cpp"]
        assert [Path(path).name for path in rows["native-app"]["headers"]] == ["api.hpp"]
        assert Path(rows["native-app"]["output"]).is_file() and Path(rows["core"]["output"]).is_file()
        assert "almond fixture argv verified" in Path(ran["output"]["stdout"]).read_text(encoding="utf-8")
        runs[profile] = {"build": built, "run": ran, "artifact": rows["native-app"]["output"]}

    projects = None
    solutions = {}
    for fmt in ("sln", "slnx"):
        flags = ("ide", "generate", "visual-studio", "--offline", "--solution-dir", "Native IDE", "--solution-format", fmt)
        first = almond(f"generate-{fmt}", *flags)
        again = almond(f"unchanged-{fmt}", *flags)
        assert again["changed_outputs"] == 0
        solution = Path(first["solution"])
        assert solution.parent == root / "Native IDE"
        if fmt == "sln":
            projects = solution_projects(solution)
            assert projects.pop("Refresh Solution")
            assert projects.keys() == {"native-app", "core"}
        else:
            xml = ElementTree.parse(solution)
            native_projects = {row.attrib["DisplayName"]: "{" + row.attrib["Id"] + "}" for row in xml.findall("./Project")}
            assert native_projects.pop("Refresh Solution")
            assert native_projects == projects
        for action in ("Build", "Rebuild", "Clean"):
            call([args.msbuild.resolve(), solution, "-nologo", f"-target:{action}", "-p:Configuration=debug", "-p:Platform=x64"],
                 root, ide_environment(env), work / f"msbuild-{fmt}-{action.lower()}.log")
            assert Path(runs["debug"]["artifact"]).is_file() == (action != "Clean"), (fmt, action)
        solutions[fmt] = first
    query = almond("query", "ide", "generate", "visual-studio", "--offline",
                   "--solution-dir", "Query IDE", "--target-query", "name=native-*,kind=executable")
    assert query["selected_targets"] == ["native-app"]
    assert "core" in query["project_files"]
    exact = almond("exact", "ide", "generate", "visual-studio", "--offline",
                   "--solution-dir", "Exact IDE", "--targets", "native-app", "core")
    assert exact["selected_targets"] == ["core", "native-app"]
    why = almond("why-system", "deps", "why", "ws2_32", "--profile", "debug", "--offline")
    assert why["target_source"] == "xmake-configured"
    assert ["workspace", "target:native-app", "system:ws2_32"] in why["paths"]
    component = almond("why-component", "deps", "why", "almond-cli-fixture::api",
                       "--profile", "debug", "--offline", "--view", "json")
    assert any(edge["from"] == "target:native-app" and edge["binding"] == "api"
               for edge in component["graph"]["edges"])
    comparison = None
    if args.vsxmake:
        comparison = compare_exporters(args, work, root, env, solutions, almond)
    assert lock_bytes == (root / "conan.lock").read_bytes()
    assert all(path.read_bytes() == value for path, value in protected.items())
    receipt = work / "contract.json"
    receipt.write_text(json.dumps({"compiler": args.compiler, "profiles": runs, "solution": solutions,
                                   "vsxmake": comparison,
                                   "lock_sha256": hashlib.sha256(lock_bytes).hexdigest(), "project_guids": projects},
                                  indent=2) + "\n", encoding="utf-8")
    return receipt


def compare_exporters(args, work, root, env, solutions, almond):
    generated = root / "build/generated/metadata.hpp"
    assert generated.read_text(encoding="utf-8") == "#pragma once\n"
    configured = almond("vsxmake-prepare", "build", "configure", "--profile", "debug", "--offline")
    stage = Path(configured["conan"]["graph"]).parent
    native = {**env, "XMAKE_CONFIGDIR": str(stage / "xmake-config"),
              "XMAKE_GLOBALDIR": str(root / "build/xmake-global"), "ALMOND_FIXTURE_TOOL": "present"}
    export = work / "vsxmake"
    call([args.xmake.resolve(), "project", "-k", "vsxmake", "-m", "debug", "-a", "x64", "-P", root, export],
         root, native, work / "vsxmake.log")
    reference, = export.rglob("*.sln")
    assert set(solution_projects(reference)) == {"native-app", "core"}

    def files(path):
        project = ElementTree.parse(path)
        return {
            entry.attrib["Include"].replace("\\", "/").rsplit("/", 1)[-1]
            for entry in project.getroot().iter()
            if entry.tag.rpartition("}")[2] in {"ClCompile", "ClInclude"} and "Include" in entry.attrib
        }

    xmake_project, = export.rglob("core.vcxproj")
    almond_project = Path(solutions["sln"]["project_files"]["core"])
    reference_files = files(xmake_project)
    owned_files = files(almond_project)
    expected = {"core.cpp", "metadata.hpp"}
    assert expected <= reference_files and expected <= owned_files, (reference_files, owned_files)
    row, = (row for row in configured["resolved_native_targets"] if row["name"] == "core")
    assert str(generated) in [str(Path(path)) for path in row["headers"]]
    return {"reference": str(reference), "project": str(almond_project), "files": sorted(expected),
            "configured_output": row["output"], "generated_header": str(generated)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--almond", type=Path, default=ROOT / "target/debug/almond.exe")
    parser.add_argument("--conan", type=Path, default=ROOT / ".venv/Scripts/conan.exe")
    parser.add_argument("--xmake", type=Path, default=shutil.which("xmake.exe"))
    parser.add_argument("--msbuild", required=True, type=Path)
    parser.add_argument("--compiler", choices=("msvc", "clang-cl"), default="msvc")
    parser.add_argument("--vsxmake", action="store_true", help="Compare native code generation in both solution exporters")
    arguments = parser.parse_args()
    if arguments.xmake is None:
        parser.error("--xmake is required when xmake.exe is absent from PATH")
    print(verify(arguments))


if __name__ == "__main__":
    main()
