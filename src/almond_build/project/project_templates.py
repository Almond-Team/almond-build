"""Install the project templates while preserving files already in the workspace."""

import json
import re
import sys

from almond_build.resources import asset_root, resource_root
from almond_build.integrations.windows import SetupError


def choose(value, label, choices):
    if value is not None:
        return value
    default = choices[0]
    if not sys.stdin.isatty():
        return default
    answers = {str(choice): choice for choice in choices}
    prompt = f"{label} ({'/'.join(answers)}) [{default}]: "
    while True:
        print(prompt, end="", file=sys.stderr, flush=True)
        line = sys.stdin.readline()
        answer = line.strip() if line else ""
        if not answer:
            return default
        if answer in answers:
            return answers[answer]
        print(f"Choose one of {', '.join(answers)}.", file=sys.stderr)


def write_new(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if not path.is_file():
            raise SetupError(f"Expected a file at {path}.")
        return
    try:
        with path.open("x", encoding="utf-8", newline="\n") as file:
            file.write(contents)
    except FileExistsError:
        if not path.is_file():
            raise


def render(template, values):
    text = (asset_root() / "templates" / f"{template}.in").read_text(encoding="utf-8")
    return re.sub(r"@([A-Z_]+)@", lambda match: values[match.group(1)], text)


def xmake_components(project, declarations):
    targets = {}
    for row in declarations["host"]:
        if component := row.get("component"):
            targets.setdefault(row.get("target", project.name), []).append(component)
    lines = ["-- Managed by almond deps."]
    for name, components in targets.items():
        lines += [
            f"target({json.dumps(name)})",
            '    set_values("almond.conan.components", ' + ", ".join(map(json.dumps, components)) + ")",
            "target_end()",
        ]
    return "\n".join(lines) + "\n"


def bazel_components(project, declarations, reports):
    repositories = {}
    for report in reports:
        for node in report.get("graph", {}).get("nodes", {}).values():
            if node.get("recipe") == "Consumer" or node.get("context") != "host" or not node.get("name"):
                continue
            name, repo = bazel_repository(node)
            repositories[name] = repo
    children = {}
    for row in declarations["host"]:
        name, _, component = row.get("component", "").partition("::")
        if name in repositories:
            target = name + (f"-{component}" if component else "")
            children.setdefault(row.get("target", project.name), []).append(f"@{repositories[name]}//:{target}")
    lines = ['almond_package = use_repo_rule("//:almond-conan.bzl", "almond_package")']
    for repo in sorted(set(repositories.values())):
        literal = json.dumps(repo)
        lines.append(f"almond_package(name = {literal}, package_name = {literal})")
    return {
        "almond-components.bzl": "ALMOND_COMPONENTS = " + json.dumps(children, indent=4) + "\n",
        "almond-packages.MODULE.bazel": "\n".join(lines) + "\n",
    }


def bazel_repository(node):
    name = node["name"]
    info = node.get("cpp_info", {}).get("root", {})
    return name, (info.get("properties") or {}).get("bazel_repository_name") or name


def scaffold(project, integration):
    name = project.name
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", name):
        raise SetupError(f"Project name {name!r} must use lower-case letters, digits, dot, underscore or hyphen.")
    identifier = re.sub(r"[^a-z0-9]", "_", name)
    if not identifier[0].isalpha():
        identifier = "almond_" + identifier
    library = project.kind == "library"
    xmake = project.backend == "xmake"
    source = f"{name}.cpp" if library else "main.cpp"
    values = {
        "PROJECT_NAME": name, "IDENTIFIER": identifier, "INTEGRATION_REFERENCE": integration,
        "PACKAGE_TYPE": "static-library" if library else "application", "SOURCE_FILE": source,
        "XMAKE_KIND": "static" if library else "binary",
        "XMAKE_HEADERS": (
            f'add_includedirs("include", {{public = true}})\n'
            f'add_headerfiles("include/({name}.hpp)")' if library else ""
        ),
        "BAZEL_KIND": "cc_library" if library else "cc_binary",
        "BAZEL_HEADERS": f'    hdrs = ["include/{name}.hpp"],\n    includes = ["include"],\n' if library else "",
        "BAZEL_TEST": (
            '\ncc_test(\n    name = "smoke",\n    srcs = ["src/main.cpp"],\n'
            f'    deps = ALMOND_COMPONENTS.get("{name}", []),\n)\n' if not library else ""
        ),
        "XMAKE_TEST": 'add_tests("smoke")' if not library else "",
        "RECIPE_LAYOUT": (
            '        self.python_requires["almond-build"].module.xmake_layout(self)'
            if xmake else '        self.folders.generators = "build/conan"'
        ),
        "RECIPE_GENERATE": (
            "        integration.XmakeToolchain(self).generate()\n"
            '        components = tuple(row["component"] for row in self.declared()["host"] if row.get("component"))\n'
            "        integration.XmakeDeps(self, components).generate()"
            if xmake else "        integration.AlmondBazelDeps(self).generate()"
        ),
        "RECIPE_BUILD": (
            '\n    def build(self):\n'
            '        xmake = self.python_requires["almond-build"].module.Xmake(self)\n'
            '        xmake.configure()\n'
            '        xmake.build()\n'
            '\n    def package(self):\n'
            '        self.python_requires["almond-build"].module.Xmake(self).install()\n'
            + (f'\n    def package_info(self):\n        self.cpp_info.libs = ["{name}"]\n' if library else '')
            if xmake else ""
        ),
    }
    templates = {
        "conanfile.py": "conanfile.py",
        f"src/{source}": "library.cpp" if library else "main.cpp",
    }
    if library:
        templates[f"include/{name}.hpp"] = "library.hpp"
    for template in ("xmake.lua",) if xmake else ("BUILD.bazel", "MODULE.bazel"):
        templates[template] = template
    if not xmake:
        templates["almond-conan.bzl"] = "almond-conan.bzl"
    for target, template in templates.items():
        write_new(project.root / target, render(template, values))
    write_new(project.root / "almond-requires.json", '{\n  "host": [],\n  "build": []\n}\n')
    if xmake:
        write_new(project.root / "almond-components.lua", xmake_components(project, {"host": []}))
    if not xmake:
        write_new(project.root / ".bazelversion", "9.2.0\n")
        write_new(project.root / ".bazelignore", "build\n")
        for name, contents in bazel_components(project, {"host": []}, ()).items():
            write_new(project.root / name, contents)
        resources = resource_root()
        patches = resources / "patches"
        if not patches.is_dir():
            patches = resources / "examples/qualification/builtin-bazel"
        for name in ("rules_cc-msvc-utf8.patch", "rules_cc-clang-cl-modules.patch"):
            write_new(project.root / name, (patches / name).read_text(encoding="utf-8"))
