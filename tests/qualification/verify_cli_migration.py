"""Record the Python CLI contract and exercise managed and native projects in isolated copies."""

import argparse
from collections import defaultdict
import contextlib
from functools import wraps
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from verify_cli import PACKAGE, ROOT, call, snapshot, write_package


def public_commands():
    import argparse

    from almond_build import cli

    class ParserCaptured(Exception):
        pass

    def capture(parser, *args, **kwargs):
        raise ParserCaptured(parser)

    def paths(parser, prefix=()):
        yield prefix
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, child in action.choices.items():
                    yield from paths(child, (*prefix, name))

    with patch.object(argparse.ArgumentParser, "parse_args", capture):
        try:
            cli.main([])
        except ParserCaptured as captured:
            return list(paths(captured.args[0]))
    raise AssertionError("CLI parser was not reached")


def capture_help(work):
    from almond_build import cli

    contract = {}
    with contextlib.chdir(work):
        for path in public_commands():
            output, error = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                try:
                    cli.main([*path, "--help"])
                except SystemExit as result:
                    assert result.code == 0 and not error.getvalue(), path
                else:
                    raise AssertionError(f"Help did not exit for {path}")
            contract[" ".join(path)] = output.getvalue().splitlines()
    return contract


def capture_candidate_help(work, cli, env, legacy_help):
    contract = {}
    for path in legacy_help:
        result = subprocess.run(
            [*map(str, cli), *path.split(), "--help"], cwd=work, env=env, capture_output=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        contract[path] = {
            "exit_code": result.returncode,
            "stdout": result.stdout.splitlines(),
            "stderr": result.stderr.splitlines(),
        }
    return contract


def solution_projects(path):
    content = path.read_text(encoding="utf-8-sig")
    return {
        name: guid.upper()
        for name, guid in re.findall(
            r'^Project\("[^"]+"\) = "([^"]+)", "[^"]+\.vcxproj", "(\{[^"]+\})"', content, re.M | re.I
        )
    }


def timed_export(receipt, arguments):
    """Measure non-overlapping phases at the Python exporter's actual call sites."""
    from almond_build import cli
    from almond_build.project import ide_export

    elapsed = defaultdict(float)

    def measure(name, operation):
        @wraps(operation)
        def wrapped(*args, **kwargs):
            start = time.perf_counter()
            try:
                return operation(*args, **kwargs)
            finally:
                elapsed[name] += time.perf_counter() - start

        return wrapped

    phases = {
        "install_dependencies": "conan_preparation",
        "xmake_run": "xmake_configure",
        "run_logged": "native_solution_fragment",
        "publish": "publish",
    }
    try:
        with contextlib.ExitStack() as stack:
            for name, phase in phases.items():
                stack.enter_context(patch.object(ide_export, name, measure(phase, getattr(ide_export, name))))
            return cli.main(arguments)
    finally:
        Path(receipt).write_text(json.dumps({key: round(value, 3) for key, value in elapsed.items()}),
                                 encoding="utf-8")


def qualify(work, mode, cli, env):
    root = work / mode
    root.mkdir()
    logs = work / f"{mode}-logs"
    logs.mkdir()
    elapsed = {}
    phases = {}

    def run(label, *args):
        start = time.perf_counter()
        result = call([*cli, "--workspace", root, *args], root, env, logs / f"{label}.log")
        elapsed[label] = round(time.perf_counter() - start, 3)
        return result

    run("init", "project", "init", "--backend", "xmake", "--kind", "app", f"--{mode}", "--offline")
    conan_env = {**env, "CONAN_HOME": str(root / "build/conan-home")}
    producer = write_package(root, "1.0", 42)
    call(
        [sys.executable, "-B", "-c", "from conan.cli.cli import main; import sys; sys.exit(main(sys.argv[1:]))",
         "export", producer, "--no-remote"],
        root, conan_env, logs / "export.log",
    )
    target = root.name
    run("add", "deps", "add", f"{PACKAGE}/1.0", "--target", target, "--offline")
    secondary = f"{target}-smoke" if mode == "managed" else "migration-probe"
    if mode == "managed":
        run("bind-smoke", "deps", "add", f"{PACKAGE}/1.0", "--target", secondary, "--offline")
    else:
        with (root / "xmake.lua").open("a", encoding="utf-8") as script:
            script.write('\ntarget("migration-probe")\n    set_kind("binary")\n    add_files("probes/probe.cpp")\n'
                         'target_end()\n')
        (root / "probes").mkdir()
        (root / "probes/probe.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")
    source = root / "src/main.cpp"
    source.write_text(
        '#include "almond_cli_fixture.hpp"\nint main() { return almond_cli_fixture() != 42; }\n',
        encoding="utf-8",
    )
    initial_lock = snapshot(root)
    info = json.loads(run("info", "project", "info"))
    profiles = json.loads(run("profiles", "project", "profile", "list"))
    assert {"debug", "release"} <= profiles["profiles"].keys()
    projects = None
    for phase in ("cold", "warm", "unchanged"):
        arguments = ["ide", "generate", "visual-studio", "--solution-dir", "solution", "--offline", "--build-missing"]
        if cli[0] == sys.executable:
            receipt = logs / f"solution-{phase}-phases.json"
            probe = "from verify_cli_migration import timed_export; import sys; sys.exit(timed_export(sys.argv[1], sys.argv[2:]))"
            probe_env = {**env, "PYTHONPATH": os.pathsep.join(map(str, (ROOT / "src", Path(__file__).parent)))}
            start = time.perf_counter()
            stdout = call([sys.executable, "-B", "-c", probe, receipt, "--workspace", root, *arguments],
                          root, probe_env, logs / f"solution-{phase}.log")
            elapsed[f"solution-{phase}"] = round(time.perf_counter() - start, 3)
            phases[phase] = json.loads(receipt.read_text(encoding="utf-8"))
        else:
            stdout = run(f"solution-{phase}", *arguments)
        report = json.loads(stdout)
        solutions = list((root / "solution").glob("*.sln"))
        assert len(solutions) == 1, report
        found = solution_projects(solutions[0])
        assert {target, secondary} <= found.keys(), (solutions[0], found)
        assert projects is None or projects == found
        projects = found
    for profile in ("debug", "release"):
        run(f"build-{profile}", "build", "project", "--profile", profile, "--target", target,
            "--build-missing", "--offline")
        run(f"run-{profile}", "build", "run", "--profile", profile, "--target", target, "--offline")
    run("build-secondary", "build", "project", "--profile", "release", "--target", secondary,
        "--build-missing", "--offline")
    assert snapshot(root) == initial_lock
    return {"info": info, "profiles": profiles, "lock": initial_lock, "project_guids": projects,
            "elapsed_seconds": elapsed, "solution_phases_seconds": phases}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True, help="New directory for capture and logs")
    parser.add_argument("--almond", type=Path, help="Run the same workflows using the supplied CLI")
    parser.add_argument("--mode", choices=("managed", "native"), action="append",
                        help="Scenario to run. Defaults to both. May be repeated.")
    parser.add_argument("--help-only", action="store_true", help="Capture command help without a toolchain")
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    sys.path.insert(0, str(ROOT / "src"))
    env = {**os.environ, "PYTHONUTF8": "1"}
    cli = [args.almond.resolve()] if args.almond else [sys.executable, "-B", "-m", "almond_build.cli"]
    if not args.almond:
        env["PYTHONPATH"] = str(ROOT / "src")
    version = call([*cli, "--version"], work, env, work / "version.log").strip()
    help_pages = capture_help(work)
    capture = {"version": version, "legacy_help": help_pages}
    if args.almond:
        capture["candidate_help"] = capture_candidate_help(work, cli, env, help_pages)
    subprocess_result = subprocess.run(
        [*map(str, cli), "invalid-migration-command"], cwd=work, env=env, capture_output=True, timeout=30
    )
    capture["argument_error_exit"] = subprocess_result.returncode
    assert capture["argument_error_exit"] == 2
    output = work / "contract.json"
    output.write_text(json.dumps(capture, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not args.help_only:
        for mode in dict.fromkeys(args.mode or ("managed", "native")):
            capture[mode] = qualify(work, mode, cli, env)
            output.write_text(json.dumps(capture, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    comparable = capture.get("candidate_help")
    if comparable is not None:
        supported = sum(page["exit_code"] == 0 and bool(page["stdout"]) for page in comparable.values())
        print(f"Captured {supported}/{len(help_pages)} legacy help paths from the candidate.")
    print(f"{version}: {len(help_pages)} reference help entries. Results: {output}")


if __name__ == "__main__":
    main()
