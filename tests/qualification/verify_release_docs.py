"""Verify optional documentation tools on the projection API fixture."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

from verify_windows import ROOT, native_commands

from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments


FIXTURE = ROOT / "examples/qualification/testing"
SYMBOLS = ("project_segment", "module_projection")


class HtmlLinks(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.links = set()
        self.anchors = set()
        self.feed(path.read_text(encoding="utf-8"))

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a" and values.get("href"):
            self.links.add(unquote(values["href"]))
        if values.get("id"):
            self.anchors.add(values["id"])


def sphinx(python, xml, work):
    if not (xml / "index.xml").is_file():
        raise SetupError(f"Expected the Doxygen XML index in {xml}.")
    environment = {**os.environ, "ALMOND_DOXYGEN_XML": str(xml.resolve())}
    command = [python, "-B", "-m", "sphinx", "-n", "-W", "-b", "html"]
    html = work / "html"
    run_logged([*command, FIXTURE / "guide", html], work / "sphinx.log", env=environment)
    home = HtmlLinks(html / "index.html")
    reference = HtmlLinks(html / "reference.html")
    targets = {link.split("#", 1)[1] for link in home.links if link.startswith("reference.html#")}
    matches = {symbol: sorted(anchor for anchor in targets & reference.anchors if symbol in anchor)
               for symbol in SYMBOLS}
    if not all(matches.values()) or "0.1.0" not in (html / "index.html").read_text(encoding="utf-8"):
        raise SetupError(f"The versioned Sphinx guide has an unresolved C++ API link: {matches}.")

    invalid = work / "invalid-guide"
    shutil.copytree(FIXTURE / "guide", invalid)
    unknown = "almond::qualification::removed_projection"
    index = invalid / "index.rst"
    index.write_text(index.read_text(encoding="utf-8").replace("almond::qualification::module_projection", unknown),
                     encoding="utf-8")
    rejected = run_logged([*command, invalid, work / "invalid-html"], work / "sphinx-invalid.log",
                          env=environment, check=False)
    if not rejected.returncode or unknown not in rejected.stdout + rejected.stderr:
        raise SetupError("Sphinx accepted a stale link to the removed API symbol.")
    versions = run_logged([python, "-B", "-c",
                           "import breathe, sphinx; print(sphinx.__version__, breathe.__version__)"], None)
    write_json(work / "sphinx.json", {
        "versions": versions.stdout.split(), "guide_version": "0.1.0", "resolved_links": matches,
        "doxygen_index_sha256": artifact_sha256(xml / "index.xml"), "stale_link_rejected": unknown,
    })


def mrdocs(tool, windows, work):
    llvm = Path(windows["clang_cl"]["path"]).with_name("clang++.exe")
    source = FIXTURE / "src/projection.cppm"
    results = []
    for standard in (20, 23):
        cell = work / f"cpp{standard}"
        cell.mkdir()
        selected = configuration(windows, "clang-cl", standard, "release", "dynamic")
        compiler, _, environment = native_commands(windows, selected)
        includes = [flag[2:] for flag in compiler if flag.startswith("/I")]
        command = [llvm, f"-std=c++{standard}", "-x", "c++-module",
                   f"-I{FIXTURE / 'include'}", *(f"-isystem{path}" for path in includes)]
        run_logged([*command, "--precompile", source, "-o", cell / "projection.pcm"],
                   cell / "compile.log", env=environment)
        commands = cell / "compile_commands.json"
        write_json(commands, [{
            "directory": str(FIXTURE), "file": str(source),
            "arguments": [str(item) for item in [*command, "-c", source]],
        }])
        output = cell / "reference.xml"
        config = cell / "mrdocs.yml"
        config.write_text(
            f"source-root: {json.dumps(FIXTURE.as_posix())}\n"
            "compilation-database: compile_commands.json\n"
            "generator: xml\n"
            "output: reference.xml\n",
            encoding="utf-8",
        )
        generation = run_logged([tool, f"--config={config}"], cell / "mrdocs.log",
                                cwd=cell, env=environment, check=False)
        xml_files = [output] if output.is_file() else list(output.rglob("*.xml"))
        xml = "\n".join(path.read_text(encoding="utf-8") for path in xml_files)
        results.append({
            "standard": standard, "native_module_compiles": True, "mrdocs_exit": generation.returncode,
            "header_template_rendered": "<name>project_segment</name>" in xml and "<template>" in xml,
            "module_template_rendered": "module_projection" in xml and "Dimension" in xml,
            "named_module_reported": "almond.qualification.projection" in xml,
            "outputs": [str(path) for path in xml_files], "diagnostics": str(cell / "mrdocs.log"),
        })
    version = run_logged([tool, "--version"], work / "version.log").stdout.strip()
    write_json(work / "mrdocs.json", {"version": version, "tests": results})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    guide = actions.add_parser("sphinx")
    guide.add_argument("--python", type=Path, required=True)
    guide.add_argument("--doxygen-xml", type=Path, required=True)
    alternate = actions.add_parser("mrdocs")
    alternate.add_argument("--executable", type=Path, required=True)
    args = parser.parse_args()
    try:
        args.work = args.work.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        if args.action == "sphinx":
            sphinx(args.python.resolve(), args.doxygen_xml.resolve(), args.work)
        else:
            windows = discover_profile_environment(args, read_manifest(args.manifest))
            mrdocs(args.executable.resolve(), windows, args.work)
    except (OSError, KeyError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-release-docs: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
