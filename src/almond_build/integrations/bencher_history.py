"""Publish Google Benchmark results to an explicitly chosen Bencher server."""

import argparse
import os
import subprocess
import sys
import uuid
from pathlib import Path

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.tools import DEFAULT_CACHE, DEFAULT_MANIFEST, project_tools, read_manifest
from almond_build.integrations.windows import SetupError
from almond_build.project.project_config import Project, workspace_root


def executable(args, *, prepare=False):
    entries = {"bencher": read_manifest(DEFAULT_MANIFEST)["optional_tools"]["bencher"]}
    root = workspace_root(required=False)
    project = Project.load(root) if root is not None else None
    selected = project_tools(project, entries, DEFAULT_CACHE, prepare=True,
                             offline=not prepare or args.offline)["bencher"]
    if not selected["path"]:
        raise SetupError(" ".join(selected["diagnostics"]))
    return Path(selected["path"])


def command(tool, raw, host, project, branch, testbed):
    return [tool, "run", "--adapter", "cpp_google", "--file", raw, "--host", host, "--project", project,
            "--branch", branch, "--testbed", testbed]


def probe(args):
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    testbed = "synthetic-windows-x64"
    rows = []
    for index, (size, wall) in enumerate(((64, 100.0), (512, 150.0))):
        name = f"Example/size:{size}"
        rows.append({"name": name, "run_name": name, "run_type": "iteration", "iterations": 1000,
                     "family_index": 0, "per_family_instance_index": index, "threads": 1,
                     "real_time": wall, "cpu_time": wall, "time_unit": "ns"})
    raw = output / "synthetic-google-benchmark.json"
    write_json(raw, {"context": {"date": "2000-01-01T00:00:00Z", "library_version": "v1.10.0", "caches": []},
                     "benchmarks": rows})
    env = {name: value for name, value in os.environ.items()
           if not name.startswith(("BENCHER_", "GITHUB_")) and name != "CI"}
    tool = "bencher" if args.request_only else executable(args)
    args_for_probe = command(tool, raw, args.host, f"cpp-adapter-check-{uuid.uuid4().hex[:12]}",
                             "synthetic", testbed)
    args_for_probe.extend(("--dry-run", "--hash", "0" * 40))
    if args.request_only:
        request = output / "request.json"
        write_json(request, {"command": list(map(str, args_for_probe)), "input": str(raw)})
        print(request)
        return
    result = run_logged(args_for_probe, output / "dry-run.log", cwd=output, env=env)
    print(result.stdout.strip())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="action", required=True)
    prepare = subcommands.add_parser("prepare")
    prepare.add_argument("--offline", action="store_true")
    dry_run = subcommands.add_parser("probe", help="Preview a synthetic Bencher CLI request locally")
    dry_run.add_argument("--host", required=True)
    dry_run.add_argument("--output", type=Path, required=True)
    dry_run.add_argument("--request-only", action="store_true", help="Write the request without running Bencher")
    publish = subcommands.add_parser("publish")
    publish.add_argument("--host", required=True)
    publish.add_argument("--project", required=True)
    publish.add_argument("--branch", required=True)
    publish.add_argument("--testbed", required=True)
    publish.add_argument("--raw", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            print(executable(args, prepare=True))
        elif args.action == "probe":
            probe(args)
        else:
            return subprocess.run(command(executable(args), args.raw.resolve(strict=True), args.host,
                                          args.project, args.branch, args.testbed), check=False).returncode
    except (OSError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"bencher-history: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
