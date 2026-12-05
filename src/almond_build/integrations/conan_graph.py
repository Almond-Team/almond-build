"""Run Conan with an explicit home and record its resolved graph."""

import json
import os
import subprocess
import sys
from pathlib import Path

from .configuration import write_text
from .windows import SetupError

CONAN_CLI = "from conan.cli.cli import main; import sys; sys.exit(main(sys.argv[1:]))"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, payload):
    write_text(path, json.dumps(payload, indent=2) + "\n")


def run_logged(arguments, log, *, cwd=None, env=None, check=True, timeout=900):
    result = subprocess.run(
        [str(argument) for argument in arguments], cwd=cwd, env=env, capture_output=True,
        encoding="utf-8", errors="replace", timeout=timeout, check=False,
    )
    if log is not None:
        write_text(log, result.stdout + result.stderr)
    if check and result.returncode:
        tail = "\n".join((result.stderr or result.stdout).splitlines()[-18:])
        raise SetupError(f"{arguments[0]} exited with {result.returncode}. Log: {log}\n{tail}")
    return result


class Conan:
    def __init__(self, home, *, xmake_root=None):
        self.home = home.resolve()
        self.env = {**os.environ, "CONAN_HOME": str(self.home), "PYTHONUTF8": "1"}
        if xmake_root is not None:
            self.env["XMAKE_GLOBALDIR"] = str(xmake_root.resolve())

    def run(self, *arguments, log=None, check=True, timeout=900):
        return run_logged(
            [sys.executable, "-B", "-c", CONAN_CLI, *arguments], log, env=self.env, check=check, timeout=timeout,
        )

    def graph(self, consumer, arguments, output):
        result = self.run("graph", "info", consumer, *arguments, "--build=never",
                          "--format=json", log=output.with_suffix(".log"), check=False)
        try:
            report = json.loads(result.stdout) if result.stdout.strip() else {}
        except json.JSONDecodeError:
            report = {}
        if result.returncode or not report.get("graph"):
            report["command_error"] = result.stderr.strip() or "Conan produced no resolved graph."
        write_json(output, report)
        return report

    def editables(self):
        return json.loads(self.run("editable", "list", "--format=json").stdout)


def profiles(directory):
    paths = [directory.resolve() / name for name in ("host.profile", "build.profile")]
    for path in paths:
        if not path.is_file():
            raise SetupError(f"Required Conan profile is missing: {path}")
    return ["-pr:h", paths[0], "-pr:b", paths[1]]


def graph_error(report):
    return report.get("command_error") or report.get("graph", {}).get("error")


def packages(report):
    nodes = report.get("graph", {}).get("nodes", {}).values()
    return [node for node in nodes if node.get("ref") and node.get("recipe") != "Consumer"]


def package_records(report):
    records = []
    for node in packages(report):
        ref = node["ref"].split("#", 1)[0]
        rrev, package_id, prev = (node.get(field) for field in ("rrev", "package_id", "prev"))
        records.append({
            "reference": ref, "recipe_revision": rrev, "package_id": package_id,
            "package_revision": prev, "context": node["context"],
            "binary": node.get("binary"), "settings": node["settings"], "options": node["options"],
            "full_reference": f"{ref}#{rrev}:{package_id}#{prev}" if all((rrev, package_id, prev)) else None,
        })
    return sorted(records, key=lambda row: (row["context"], row["reference"]))


def python_requires(report):
    return sorted({ref for node in report.get("graph", {}).get("nodes", {}).values()
                   for ref in (node.get("python_requires") or {})})


def dependency_edges(report):
    nodes = report.get("graph", {}).get("nodes", {})
    edges = [{
        "from": node.get("ref") or "consumer", "from_context": node["context"],
        "to_context": nodes.get(child, {}).get("context", ""), **requirement,
    } for node in nodes.values() for child, requirement in (node.get("dependencies") or {}).items()]
    return sorted(edges, key=lambda row: (row["from_context"], row["from"], row["to_context"], row["ref"]))
