"""Prepare and run formatting, build-file linting, and API documentation."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as xml
from pathlib import Path

if __package__:
    from . import _checkout
else:
    import _checkout

from almond_build.integrations.conan_graph import run_logged, write_json
from almond_build.integrations.tools import (
    PROJECT_ROOT, add_tool_arguments, prepare_tools, read_manifest, resolve_tool, tool_overrides,
)
from almond_build.integrations.windows import SetupError
from almond_build.resources import asset_root

FIXTURE = PROJECT_ROOT / "examples/qualification/testing"
QUALITY = asset_root() / "quality"
CPP_SUFFIXES = {".cpp", ".cppm", ".hpp"}
MODULE_NAME = "almond.qualification.projection"
HEADER_API = "almond::qualification::project_segment"
MODULE_API = "almond::qualification::module_projection"
MODULE_API_LINK = "almond_qualification_module_projection"


def selected_tools(args):
    manifest = read_manifest(args.manifest)
    provisioned = manifest.get("quality_tools", {})
    if args.command == "format":
        entries = {"clang-format": {"version": manifest["clang_version"]}}
    elif args.command == "docs":
        entries = {"doxygen": provisioned["doxygen"]}
    elif args.command == "lint":
        entries = {name: provisioned[name] for name in ("buildifier", "stylua", "ruff")}
    else:
        entries = provisioned
    overrides = tool_overrides(args.tool, entries)
    selected = prepare_tools(entries, args.cache_dir, overrides, offline=args.offline)
    for name, result in selected.items():
        if not result["path"]:
            raise SetupError("\n".join(result["diagnostics"]))
        print(f"{name} {result['version']} ({result['source']})", file=sys.stderr)
    return {name: row["path"] for name, row in selected.items()}


def clang_tidy(compiler, manifest):
    entry = {"version": read_manifest(manifest)["clang_version"]}
    tool = Path(compiler).with_name("clang-tidy.exe")
    result = resolve_tool("clang-tidy", entry, PROJECT_ROOT / "build/tools", tool)
    if not result["path"]:
        raise SetupError("\n".join(result["diagnostics"]))
    return result["path"]


def expect_diagnostic(command, log, filename, diagnostic=None, **kwargs):
    result = run_logged(command, log, check=False, **kwargs)
    output = result.stdout + result.stderr
    if not result.returncode or filename not in output or (diagnostic and diagnostic not in output):
        raise SetupError(f"Expected a diagnostic for {filename}. See {log}.")


def format_cpp(path, work, *, fix, probe):
    files = sorted(file for directory in ("include", "src", "tests", "negative")
                   for file in (FIXTURE / directory).rglob("*")
                   if file.suffix in CPP_SUFFIXES and file.is_file())
    command = [path, f"--style=file:{(QUALITY / '.clang-format').as_posix()}", "--Werror"]
    flags = ["-i"] if fix else ["--dry-run"]
    before = {file: file.read_bytes() for file in files} if not fix else {}
    run_logged([*command, *flags, *files], work / "format.log")
    if any(file.read_bytes() != content for file, content in before.items()):
        raise SetupError("The clang-format check modified a qualification source.")
    if probe:
        sample = work / "unformatted.cppm"
        sample.write_text("export  module   almond.unformatted;\n", encoding="utf-8")
        original = sample.read_bytes()
        expect_diagnostic([*command, "--dry-run", sample], work / "unformatted.log",
                          sample.name, "clang-format-violations")
        if sample.read_bytes() != original:
            raise SetupError("The clang-format check modified the rejected module.")


def lint_build_files(tools, work, *, probe):
    diagnostics = FIXTURE.parent / "instrumentation"
    checks = [
        ("buildifier", [tools["buildifier"], "-mode=check", "-lint=warn"],
         [FIXTURE / "BUILD.bazel", FIXTURE / "MODULE.bazel", PROJECT_ROOT / "bazel/rules/test.bzl",
          *sorted((diagnostics / "consumer").glob("*.bazel"))],
         "BUILD.bazel", 'alias( name="invalid_style", actual=":projection_header" )\n'),
        ("stylua", [tools["stylua"], "--check", "--config-path", QUALITY / "stylua.toml"],
         [FIXTURE / "xmake.lua", PROJECT_ROOT / "xmake/rules/test.lua", *sorted(diagnostics.glob("*/xmake.lua"))],
         "xmake.lua", "local   invalid_style=1\n"),
        ("ruff", [tools["ruff"], "check", "--config", QUALITY / "ruff.toml", "--no-cache"],
         [*sorted((PROJECT_ROOT / "scripts").rglob("*.py")),
          *sorted((PROJECT_ROOT / "tools").glob("*.py")),
          *sorted((PROJECT_ROOT / "src").rglob("*.py")),
          *sorted((PROJECT_ROOT / "tests").rglob("*.py")), FIXTURE / "conanfile.py",
          *sorted(diagnostics.glob("*/conanfile.py"))],
         "conanfile.py", "unresolved_qualification_name()\n"),
    ]
    for name, command, files, sample_name, contents in checks:
        run_logged([*command, *files], work / f"{name}.log", cwd=PROJECT_ROOT)
        if probe:
            negative = work / name
            negative.mkdir()
            sample = negative / sample_name
            sample.write_text(contents, encoding="utf-8")
            expect_diagnostic([*command, sample], work / f"{name}-rejected.log", sample.name)


def doxygen(path, source, output, log, *, check=True):
    return run_logged([path, "Doxyfile"], log, cwd=source, check=check,
                      env=os.environ | {"ALMOND_DOXYGEN_OUTPUT": str(output)})


def verify_api(output):
    database = output / "xml"
    index = xml.parse(database / "index.xml")
    module = next((entry for entry in index.findall(".//compound")
                   if entry.get("kind") == "module" and entry.findtext("name") == MODULE_NAME), None)
    if module is None or not (output / "html/index.html").is_file():
        raise SetupError("Doxygen omitted the named module or the API landing page.")

    entities = {}
    for path in database.glob("*.xml"):
        for item in xml.parse(path).findall(".//memberdef[@kind='function']"):
            name = item.findtext("qualifiedname")
            if name in (HEADER_API, MODULE_API) and item.find("templateparamlist") is not None:
                ids = {item.get("id")} | {anchor.get("id") for anchor in item.findall(".//anchor")}
                entities.setdefault(name, set()).update(ids)
    module_doc = xml.parse(database / (module.get("refid") + ".xml"))
    module_links = {module.get("refid")} | {
        anchor.get("id") for anchor in module_doc.findall("./compounddef/detaileddescription//anchor")
    }
    landing_page = xml.parse(database / "indexpage.xml")
    links = {item.get("refid") for item in landing_page.findall(".//ref")}
    if (set(entities) != {HEADER_API, MODULE_API} or not (module_links & links)
            or any(not (ids & links) for ids in entities.values())):
        raise SetupError("Doxygen omitted an API template or its resolved link from the landing page.")
    return {"module": MODULE_NAME, "templates": sorted(entities), "landing_page": "html/index.html"}


def api_documentation(path, work, *, probe):
    output = work / "api"
    doxygen(path, FIXTURE, output, work / "doxygen.log")
    write_json(work / "api.json", verify_api(output))
    if probe:
        source = work / "broken-source"
        source.mkdir()
        for directory in ("include", "src"):
            shutil.copytree(FIXTURE / directory, source / directory)
        shutil.copyfile(FIXTURE / "Doxyfile", source / "Doxyfile")
        page = (FIXTURE / "API.md").read_text(encoding="utf-8")
        bad_reference = "almond_qualification_removed_projection"
        (source / "API.md").write_text(page.replace(MODULE_API_LINK, bad_reference), encoding="utf-8")
        result = doxygen(path, source, work / "broken-api", work / "doxygen-broken.log", check=False)
        if not result.returncode or bad_reference not in result.stdout + result.stderr:
            raise SetupError("Doxygen did not reject the broken API link.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_tool_arguments(parser)
    parser.add_argument("command", choices=("prepare", "format", "lint", "docs"))
    parser.add_argument("--work", type=Path)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--fix", action="store_true", help="Apply clang-format to the qualification sources")
    parser.add_argument("--probe", action="store_true", help="Check rejection of a broken input copy")
    args = parser.parse_args()
    if args.command != "prepare" and args.work is None:
        parser.error("--work is required for format, lint, and docs.")
    if args.fix and (args.command != "format" or args.probe):
        parser.error("--fix applies only to format without --probe.")
    try:
        tools = selected_tools(args)
        if args.command == "prepare":
            print(json.dumps(tools, indent=2))
            return 0
        work = args.work.resolve()
        work.mkdir(parents=True, exist_ok=False)
        if args.command == "format":
            format_cpp(tools["clang-format"], work, fix=args.fix, probe=args.probe)
        elif args.command == "lint":
            lint_build_files(tools, work, probe=args.probe)
        else:
            api_documentation(tools["doxygen"], work, probe=args.probe)
    except (SetupError, OSError, ValueError, subprocess.SubprocessError, xml.ParseError) as error:
        print(f"quality: {error}", file=sys.stderr)
        return 1
    print(work)


if __name__ == "__main__":
    sys.exit(main())
