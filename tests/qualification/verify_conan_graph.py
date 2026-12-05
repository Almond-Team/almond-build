
"""Check native Conan resolution, tool isolation, conflicts and lockfiles."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "examples/qualification/graph"

sys.path.insert(0, str(FIXTURES))
from check_policy import check_policy


def checked(command, env, *, fail=False):
    run = subprocess.run([str(x) for x in command], cwd=ROOT, env=env, text=True,
                         encoding="utf-8", errors="replace", capture_output=True, timeout=240)
    if bool(run.returncode) != fail:
        raise RuntimeError(f"Unexpected exit {run.returncode}: {command}\n{run.stdout}\n{run.stderr}")
    return run.stdout, run.stderr


def package_nodes(graph):
    return [node for key, node in graph["graph"]["nodes"].items() if key != "0"]


def verify(args):
    env = os.environ.copy()
    env["CONAN_HOME"] = str(args.workspace / "conan")
    clean_profiles = [f"-pr:h={args.host}", f"-pr:b={args.build}"]

    def conan(*command, fail=False):
        return checked([args.conan, *command], env, fail=fail)

    def graph(example, *options):
        output, _ = conan("graph", "info", FIXTURES / example, *clean_profiles, *options, "--format=json")
        return json.loads(output)

    conan("create", FIXTURES / "minimal", "--version=1.0", *clean_profiles)
    direct = package_nodes(graph("direct"))
    assert [(node["name"], node["context"]) for node in direct] == [("almond-minimal", "host")]
    print("3.1 direct: almond-minimal/1.0, host")

    conan("create", FIXTURES / "stamp", *clean_profiles)
    context = package_nodes(graph("context"))
    assert {(n["name"], n["context"]) for n in context} == {
        ("almond-minimal", "host"), ("almond-qualification-stamp", "build"),
    }
    generated = args.workspace / "generated"
    conan("install", FIXTURES / "context", *clean_profiles, "--build=never", "-of", generated)
    assert (generated / "tool-context.txt").read_text().strip() == "almond-build-tool-context"
    assert "include" in (generated / "host-includes.txt").read_text()
    assert "almond-qualification-stamp" not in (generated / "host-includes.txt").read_text()
    print("3.2 context: build tool ran and host interface contains only library headers")

    conan("export", FIXTURES / "eigen-bridge")
    diamond = graph("diamond")
    nodes = package_nodes(diamond)
    eigen = [n for n in nodes if n["name"] == "eigen"]
    assert len(eigen) == 1 and eigen[0]["version"] == "5.0.1" and eigen[0]["context"] == "host"
    edges = diamond["graph"]["nodes"]
    eigen_id = str(eigen[0]["id"])
    bridge_id = next(str(n["id"]) for n in nodes if n["name"] == "almond-eigen-bridge")
    assert eigen_id in edges["0"]["dependencies"] and eigen_id in edges[bridge_id]["dependencies"]
    print("3.3 diamond: direct and transitive edges share one Eigen 5.0.1 host node")

    error_json, error = conan("graph", "info", FIXTURES / "conflict", *clean_profiles, "--format=json", fail=True)
    conflict = error + error_json
    assert all(value in conflict for value in ("eigen/3.4.0", "eigen/5.0.1", "almond-eigen-bridge", "conflict")), conflict
    print("3.4 conflict: both Eigen versions and the transitive origin were reported")

    policy = json.loads((FIXTURES / "policy.json").read_text())
    assert check_policy(diamond, policy) == []
    different = graph("diamond", "-o", "almond-eigen-bridge/*:alignment=32")
    assert check_policy(different, policy) == ["almond-eigen-bridge:alignment: expected 16, found 32"]
    print("3.5 policy: baseline accepted and alignment deviation reported")

    if args.create_lock:
        conan("lock", "create", FIXTURES / "lock", *clean_profiles,
              "--lockfile=", f"--lockfile-out={args.create_lock}")
    lock_path = args.create_lock or FIXTURES / "lock" / "conan.lock"
    conan("export", FIXTURES / "minimal", "--version=1.1")
    unlocked = package_nodes(graph("lock", "--lockfile=", "--no-remote"))
    locked = package_nodes(graph("lock", f"--lockfile={lock_path}", "--no-remote"))
    assert [n["version"] for n in unlocked] == ["1.1"], unlocked
    assert [n["version"] for n in locked] == ["1.0"], locked
    print("3.10 lock: unlocked 1.1; committed lock resolves 1.0")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--conan", default=shutil.which("conan"))
    parser.add_argument("--host", type=Path, required=True)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--create-lock", type=Path)
    parser.add_argument("--work-dir", type=Path, default=ROOT / "build/qualification/graph")
    args = parser.parse_args()
    if not args.conan:
        parser.error("Conan executable was not found")
    args.host = args.host.resolve()
    args.build = args.build.resolve()
    args.work_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.work_dir.resolve()) as directory:
        args.workspace = Path(directory)
        verify(args)


if __name__ == "__main__":
    main()
