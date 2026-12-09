"""Verify locked vendoring and Conan editables from a pinned Git checkout."""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

from cli_support import ROOT, call, write_package


def verify(args):
    work = args.work.resolve()
    root = work / "w"
    root.mkdir(parents=True, exist_ok=False)
    conan = args.conan.resolve()
    git = Path(shutil.which("git.exe"))
    env = {**os.environ, "CONAN_HOME": str(work / "h"), "ALMOND_CONAN_PATH": str(conan),
           "ALMOND_XMAKE_PATH": str(args.xmake.resolve()), "PYTHONUTF8": "1"}

    def run_git(directory, *arguments):
        return call([git, "-c", "user.name=Almond qualification", "-c", "user.email=qualification@example.invalid",
                     "-c", "commit.gpgsign=false", "-c", "protocol.file.allow=always", *arguments],
                    directory, env, work / "git-last.log")

    source = write_package(work, "1.0", 42)
    shipped = root / "vendor/locked"
    shutil.copytree(source, shipped)
    for package in ("almond-local-transitive", "almond-local-tool"):
        producer = work / package
        shutil.copytree(source, producer)
        recipe = producer / "conanfile.py"
        recipe.write_text(recipe.read_text(encoding="utf-8").replace("almond-cli-fixture", package), encoding="utf-8")
        call([conan, "export", producer, "--no-remote"], root, env, work / f"{package}-export.log")
    recipe = shipped / "conanfile.py"
    recipe.write_text(recipe.read_text(encoding="utf-8") + '\n    requires = "almond-local-transitive/1.0"\n',
                      encoding="utf-8")
    exported = json.loads(call([conan, "export", shipped, "--format=json", "--no-remote"], root,
                               {**env, "CONAN_HOME": str(work / "probe-home")}, work / "probe-export.log"))
    (root / "almond-vendor.json").write_text(json.dumps({"almond-cli-fixture": {
        "path": "vendor/locked", "reference": exported["reference"],
    }}), encoding="utf-8")
    editable = work / "editable"
    shutil.copytree(source, editable)
    edited = editable / "conanfile.py"
    edited.write_text(edited.read_text(encoding="utf-8").replace("almond-cli-fixture", "almond-local-editable") + '''
    def layout(self):
        self.cpp.source.includedirs = ["include"]
''', encoding="utf-8")
    run_git(editable, "init")
    run_git(editable, "add", ".")
    run_git(editable, "commit", "-m", "Test checkout")
    run_git(root, "init")
    run_git(root, "submodule", "add", str(editable), "vendor/editable")
    (root / "almond-editables.json").write_text(json.dumps({"almond-local-editable/1.0": "vendor/editable"}),
                                                encoding="utf-8")
    (root / "almond.lua").write_text('''workspace "local-dependencies"
    backend "xmake"
profile "debug"
project "probe"
    kind "executable"
    files { "main.cpp" }
    syslinks { "ws2_32" }
hostrequire "almond-cli-fixture/1.0"
    component("probe", "root")
hostrequire "almond-local-editable/1.0"
buildrequire "almond-local-tool/1.0"
''', encoding="utf-8")
    (root / "main.cpp").write_text('#include "almond_cli_fixture.hpp"\nint main() { return almond_cli_fixture() != 42; }\n',
                                   encoding="utf-8")
    base = [args.almond.resolve(), "--workspace", root]

    def almond(label, *arguments):
        return json.loads(call([*base, *arguments], root, env, work / f"{label}.log"))

    assert not almond("status", "deps", "editable", "status")["editables"][0]["registered"]
    enabled = almond("enable", "deps", "editable", "enable", "almond-local-editable")["editables"][0]
    assert enabled["registered"] and enabled["pinned"] == enabled["head"]
    assert almond("vendor-sync", "deps", "vendor", "sync")["exported"] == [exported["reference"]]
    build = almond("build", "build", "--profile", "debug", "--offline", "--build-missing")
    vendor = almond("why-vendor", "deps", "why", "almond-cli-fixture", "--offline")
    live = almond("why-editable", "deps", "why", "almond-local-editable", "--offline")
    transit = almond("why-transitive", "deps", "why", "almond-local-transitive", "--view", "dot", "--offline")
    system = almond("why-system", "deps", "why", "ws2_32", "--offline")
    tree = almond("graph", "deps", "graph", "--offline")
    assert ["workspace", "target:probe", "system:ws2_32"] in system["paths"]
    assert "digraph almond" in transit["view"] and "already listed" in tree["view"]
    nodes = tree["graph"]["nodes"]
    tool, = (id for id, row in nodes.items() if row["name"] == "almond-local-tool")
    assert nodes[tool]["context"] == "build"
    assert any(edge["to"] == tool and edge["relation"] == "tool" and edge["runtime"]
               for edge in tree["graph"]["edges"])
    assert any(nodes[path[-2]]["name"] == "almond-cli-fixture" for path in transit["paths"] if len(path) >= 3)
    assert any(node["conan"]["vendor"] and node["conan"]["workspace_source"].replace("\\", "/") == "vendor/locked"
               for node in vendor["graph"]["nodes"].values() if node["name"] == "almond-cli-fixture")
    assert any(node["conan"]["editable"] and node["conan"]["git_revision"] == enabled["pinned"]
               and node["conan"]["workspace_source"].replace("\\", "/") == "vendor/editable"
               for node in live["graph"]["nodes"].values()
               if node["name"] == "almond-local-editable")
    lock = (root / "conan.lock").read_bytes()
    (shipped / "include/almond_cli_fixture.hpp").write_text("#pragma once\nconstexpr int almond_cli_fixture(){return 2;}\n")
    rejected = subprocess.run([*base, "build", "configure", "--offline"], cwd=root, env=env, capture_output=True, check=False)
    (work / "changed-vendor.log").write_bytes(rejected.stdout + rejected.stderr)
    assert rejected.returncode == 1 and b"expected" in rejected.stderr and (root / "conan.lock").read_bytes() == lock
    disabled = almond("disable", "deps", "editable", "disable", "almond-local-editable")
    assert not disabled["editables"][0]["registered"]
    lifecycle = editable_lifecycle(work, args, editable, env, run_git)
    receipt = work / "contract.json"
    receipt.write_text(json.dumps({"build": build, "vendor": vendor, "editable": live, "transitive": transit,
                                   "system": system, "graph": tree, "editable_lifecycle": lifecycle},
                                  indent=2) + "\n", encoding="utf-8")
    return receipt


def editable_lifecycle(work, args, source, environment, git):
    root = work / "editable-lifecycle"
    root.mkdir()
    git(root, "init")
    (root / ".gitignore").write_text("build/\n.xmake/\n", encoding="utf-8")
    (root / "almond.lua").write_text('''workspace "editable-lifecycle"
    backend "xmake"
    dependencyfile "almond-deps.toml"
profile "debug"
profile "release"
    mode "release"
project "probe"
    kind "executable"
    files { "main.cpp" }
''', encoding="utf-8")
    sidecar = root / "almond-deps.toml"
    sidecar.write_text("host = [] # preserve this comment\n", encoding="utf-8")
    (root / "main.cpp").write_text('#include "almond_cli_fixture.hpp"\nint main() { return almond_cli_fixture() < 42; }\n',
                                   encoding="utf-8")
    base = [args.almond.resolve(), "--workspace", root]

    def almond(label, *arguments):
        return json.loads(call([*base, *arguments], root, environment, work / f"editable-{label}.log"))

    reference = "almond-local-editable/1.0"
    added = almond("add", "deps", "editable", "add", source, "--conan-ref", reference,
                   "--bind", "probe=root", "--offline")
    assert not (root / "almond-editables.json").exists() and not (root / "conan.lock").exists()
    applied_add = almond("apply-add", "deps", "lock", "apply", added["id"])
    assert applied_add["changed"] == 3 and "# preserve this comment" in sidecar.read_text(encoding="utf-8")
    assert almond("apply-add-again", "deps", "lock", "apply", added["id"])["changed"] == 0
    old = added["git"]["next"]
    current = almond("enable-again", "deps", "editable", "enable", "almond-local-editable", "--offline")
    assert current["editables"][0]["head"] == old and current["editables"][0]["registered"]
    checkout = root / "vendor/almond-local-editable"
    header = source / "include/almond_cli_fixture.hpp"
    header.write_text(header.read_text(encoding="utf-8").replace("42", "43"), encoding="utf-8")
    git(source, "add", ".")
    git(source, "commit", "-m", "Update editable fixture")
    new = git(source, "rev-parse", "HEAD").strip()
    assert new != old
    git(checkout, "fetch", "origin")
    preview = almond("update-preview", "deps", "editable", "update", reference, "--commit", new, "--preview", "--offline")
    assert preview["git"]["previous"] == old and preview["git"]["next"] == new
    assert git(checkout, "rev-parse", "HEAD").strip() == old
    git(checkout, "checkout", "--detach", new)
    repaired = almond("sync", "deps", "editable", "sync", reference, "--offline")
    assert repaired["editables"][0]["head"] == old
    applied_update = almond("apply-update", "deps", "lock", "apply", preview["id"])
    assert git(checkout, "rev-parse", "HEAD").strip() == new
    assert new in git(root, "ls-files", "--stage", "--", "vendor/almond-local-editable")
    assert almond("apply-update-again", "deps", "lock", "apply", preview["id"])["changed"] == 0
    final = almond("final", "deps", "editable", "status", "--offline")
    assert final["editables"][0]["registered"] and final["editables"][0]["pinned"] == new
    return {"added": added, "applied_add": applied_add, "update": preview,
            "applied_update": applied_update, "status": final}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--xmake", required=True, type=Path)
    parser.add_argument("--conan", type=Path, default=ROOT / ".venv/Scripts/conan.exe")
    parser.add_argument("--almond", type=Path, default=ROOT / "target/debug/almond.exe")
    print(verify(parser.parse_args()))
