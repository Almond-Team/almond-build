"""Exercise reviewed dependency edits against the local Conan package cache."""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

from cli_support import ROOT, call
from verify_rust_managed import ARGUMENTS, create_workspace, export_recipes


def verify(args):
    work = args.work.resolve()
    root = create_workspace(work, args.compiler, True)
    manifest = root / "almond.lua"
    sidecar = root / "almond-deps.toml"
    sidecar.write_text('# Conan dependencies\nhost = [] # project libraries\n\n[[build]]\n'
                       'reference = "almond-cli-generator/1.0" # build tool\n', encoding="utf-8")
    conan = args.conan.resolve()
    env = {**os.environ, "CONAN_HOME": str(work / "h"), "ALMOND_CONAN_PATH": str(conan),
           "ALMOND_XMAKE_PATH": str(args.xmake.resolve()), "PYTHONUTF8": "1"}
    export_recipes(work, root, conan, env)

    def almond(label, *arguments):
        return json.loads(call([args.almond.resolve(), "--workspace", root, *arguments],
                               root, env, work / f"{label}.log"))

    lock = root / "conan.lock"
    empty = almond("lock-preview", "deps", "lock", "preview", "--offline")
    assert not lock.exists() and len(empty["profiles"]) == 2
    assert almond("lock-apply", "deps", "lock", "apply", empty["id"])["changed"] == 1
    start = lock.read_bytes(), sidecar.read_bytes()
    addition = ("deps", "add", "almond-cli-fixture/[>=1.0 <3]", "--bind", "core=api:public",
                "--option", "with_marker=True", "--offline")
    discarded = almond("add-before-source-edit", *addition)
    with manifest.open("a", encoding="utf-8") as source:
        source.write("\n-- Map the reviewed inputs to this revision.\n")
    rejected = subprocess.run([args.almond.resolve(), "--workspace", root, "--format", "json", "deps",
                               "lock", "apply", discarded["id"]], cwd=root, env=env, capture_output=True, check=False)
    (work / "stale.log").write_bytes(rejected.stdout + rejected.stderr)
    assert rejected.returncode == 1 and json.loads(rejected.stdout)["diagnostic_code"] == "ALMOND-DEPENDENCY-CANDIDATE-STALE"
    assert (lock.read_bytes(), sidecar.read_bytes()) == start
    manifest_before = manifest.read_bytes()
    add = almond("add", *addition)
    assert almond("apply-add", "deps", "lock", "apply", add["id"])["changed"] == 2
    assert almond("apply-add-again", "deps", "lock", "apply", add["id"])["changed"] == 0
    text = sidecar.read_text(encoding="utf-8")
    assert "# project libraries" in text and "# build tool" in text
    assert "with_marker" in text and "core" in text and "api" in text
    assert manifest.read_bytes() == manifest_before
    built = almond("build", "build", "--profile", "debug", "--offline", "--build-missing")
    ran = almond("run", "build", "run", "--target", "app", "--profile", "debug", "--offline", "--", *ARGUMENTS)
    assert "almond fixture argv verified" in Path(ran["output"]["stdout"]).read_text(encoding="utf-8")

    producer = work / "producer-2.0"
    shutil.copytree(work / "producer-1.0", producer)
    recipe = producer / "conanfile.py"
    recipe.write_text(recipe.read_text(encoding="utf-8").replace("version = '1.0'", "version = '2.0'"), encoding="utf-8")
    call([conan, "export", producer, "--no-remote"], root, env, work / "export-v2.log")
    update = almond("update", "deps", "update", "almond-cli-fixture", "--offline")
    assert any("almond-cli-fixture/2.0" in ref for _, ref in update["lock_diff"]["added"]), update
    assert any("almond-cli-fixture/1.0" in ref for _, ref in update["lock_diff"]["removed"]), update
    assert almond("apply-update", "deps", "lock", "apply", update["id"])["changed"] == 1
    assert sidecar.read_text(encoding="utf-8") == text
    updated = almond("build-updated", "build", "--profile", "debug", "--offline", "--build-missing")

    remove = almond("remove", "deps", "remove", "almond-cli-fixture", "--offline")
    assert almond("apply-remove", "deps", "lock", "apply", remove["id"])["changed"] == 2
    assert "almond-cli-fixture" not in sidecar.read_text(encoding="utf-8")
    assert '"almond-cli-generator/1.0' in lock.read_text(encoding="utf-8")
    manifest.write_bytes(b"".join(line for line in manifest_before.splitlines(keepends=True)
                                  if b'dependencyfile "almond-deps.toml"' not in line))
    computed_before = manifest.read_bytes(), sidecar.read_bytes(), lock.read_bytes()
    computed = almond("computed", *addition)
    assert computed["status"] == "manual-edit" and 'component("core", "api", "public")' in computed["change"]["declaration"]
    assert (manifest.read_bytes(), sidecar.read_bytes(), lock.read_bytes()) == computed_before
    receipt = work / "contract.json"
    receipt.write_text(json.dumps({"add": add, "update": update, "remove": remove, "manual": computed,
                                   "build": built, "updated": updated}, indent=2) + "\n", encoding="utf-8")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--xmake", required=True, type=Path)
    parser.add_argument("--compiler", choices=("msvc", "clang-cl"), default="msvc")
    parser.add_argument("--conan", type=Path, default=ROOT / ".venv/Scripts/conan.exe")
    parser.add_argument("--almond", type=Path, default=ROOT / "target/debug/almond.exe")
    print(verify(parser.parse_args()))
