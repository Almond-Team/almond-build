"""Compare Visual Studio solution generation on the same managed sources and Conan lock."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time
import tomllib

from verify_cli import ROOT, call
from verify_cli_migration import solution_projects
from verify_rust_migration import FIXTURE


def verify(args):
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    roots = {kind: work / kind for kind in ("python", "rust")}
    for root in roots.values():
        shutil.copytree(FIXTURE, root)
    environ = {**os.environ, "PYTHONUTF8": "1", "ALMOND_XMAKE_PATH": str(args.xmake.resolve()),
               "ALMOND_CONAN_PATH": str(args.conan.resolve()),
               "PYTHONPATH": os.pathsep.join(map(str, (ROOT / "src", Path(__file__).parent)))}
    python = [sys.executable, "-B", "-m", "almond_build.cli"]
    rust = [str(args.almond.resolve())]
    target_names = {row.get("name", name): name for name, row in
                    tomllib.loads((FIXTURE / "almond.toml").read_text(encoding="utf-8"))["targets"].items()}

    def invoke(kind, label, command, *arguments):
        root = roots[kind]
        environment = {**environ, "CONAN_HOME": str(root / "build/conan-home")}
        start = time.perf_counter()
        output = call([*command, *arguments], root, environment, work / f"{kind}-{label}.log")
        return output, round((time.perf_counter() - start) * 1000)

    for kind, root in roots.items():
        invoke(kind, "export", [args.conan.resolve()], "export", root / "provider", "--no-remote")
    invoke("python", "generate", python, "project", "generate")
    invoke("python", "lock", python, "deps", "lock", "create", "--offline")
    lock = (roots["python"] / "conan.lock").read_bytes()
    (roots["rust"] / "conan.lock").write_bytes(lock)
    preview, _ = invoke("rust", "preview", rust, "project", "migrate", "preview")
    invoke("rust", "apply", rust, "project", "migrate", "apply", json.loads(preview)["id"])

    def solution_report(kind):
        root = roots[kind]
        arguments = ["ide", "generate", "visual-studio", "--solution-dir", "solution", "--offline", "--build-missing"]
        rows = {}
        for phase in ("cold", "warm", "unchanged"):
            if kind == "python":
                receipt = work / f"python-{phase}-phases.json"
                instrument = ("from verify_cli_migration import timed_export;"
                              "import sys; sys.exit(timed_export(sys.argv[1], sys.argv[2:]))")
                output, elapsed = invoke(kind, phase, [sys.executable, "-B", "-c", instrument, str(receipt)],
                                         *arguments)
                phases = {name: round(seconds * 1000)
                          for name, seconds in json.loads(receipt.read_text(encoding="utf-8")).items()}
                rows[phase] = {"wall_ms": elapsed, "phases_ms": phases}
            else:
                logs = root / "build/almond/logs"
                before = set(logs.iterdir()) if logs.exists() else set()
                output, elapsed = invoke(kind, phase, rust, *arguments, "--solution-format", "sln")
                report = json.loads(output)
                calls = len(set(logs.iterdir()) - before)
                rows[phase] = {"wall_ms": elapsed, "phases_ms": report["timing_ms"],
                               "backend_and_tool_calls": calls, "changed_outputs": report["changed_outputs"]}
                if phase != "cold":
                    assert calls == 0 and report["changed_outputs"] == 0
            solution, = (root / "solution").glob("*.sln")
            rows[phase]["solution_hash"] = hashlib.sha256(solution.read_bytes()).hexdigest()
            rows[phase]["projects"] = sorted(target_names.get(name, name) for name in solution_projects(solution))
            assert (root / "conan.lock").read_bytes() == lock
        assert len({row["solution_hash"] for row in rows.values()}) == 1
        return rows

    legacy = solution_report("python")
    candidate = solution_report("rust")
    assert {"core", "math", "cpp-probe"} <= set(legacy["cold"]["projects"])
    assert set(legacy["cold"]["projects"]) <= set(candidate["cold"]["projects"])
    report = work / "contract.json"
    report.write_text(json.dumps({"profiles": "all", "lock_sha256": hashlib.sha256(lock).hexdigest(),
                                  "python": legacy, "rust": candidate}, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--almond", type=Path, default=ROOT / "target/release/almond.exe")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--conan", type=Path, required=True)
    parser.add_argument("--xmake", type=Path, required=True)
    print(verify(parser.parse_args()))
