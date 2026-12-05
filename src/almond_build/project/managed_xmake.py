"""Translate a prepared managed selection to Xmake's project declarations."""

import json
from pathlib import Path


COMPILE_SOURCES = {".c", ".cc", ".cpp", ".cxx", ".cppm", ".ixx", ".mpp", ".cxxm", ".ccm"}


def quoted(value):
    return json.dumps(value, ensure_ascii=False)


def call(name, *values, settings=None):
    arguments = [quoted(value) for value in values]
    if settings:
        arguments.append(settings)
    return f"{name}({', '.join(arguments)})"


def header_pattern(path, include):
    for directory in sorted(include, key=len, reverse=True):
        prefix = directory + "/"
        if path.startswith(prefix):
            return prefix + "(" + path[len(prefix):] + ")"
    return path


def targets_lua(selected, workspace, builddir):
    workspace = Path(workspace).resolve()
    builddir = Path(builddir)
    targets = selected["targets"]
    extensions = {key: rule for key, rule in selected["extensions"].items() if rule["backend"] == "xmake"}
    lines = ["-- Prepared by Conan for the selected Almond profile."]
    for path in dict.fromkeys(rule["path"] for rule in extensions.values()):
        lines.append(call("includes", (workspace / path).as_posix()))
    for key, row in targets.items():
        kind = {"header-only": "headeronly", "executable": "binary", "test": "binary"}.get(row["kind"], row["kind"])
        lines += [call("target", row["name"]), call("set_kind", kind)]
        for field, function, public in (
            ("sources", "add_files", False), ("exclude_sources", "remove_files", False),
            ("headers", "add_headerfiles", False), ("public_includes", "add_includedirs", True),
            ("private_includes", "add_includedirs", False), ("public_defines", "add_defines", True),
            ("private_defines", "add_defines", False), ("deps", "add_deps", False),
            ("public_deps", "add_deps", True), ("syslinks", "add_syslinks", False),
            ("cflags", "add_cflags", False), ("cxxflags", "add_cxxflags", False),
        ):
            values = row[field]
            if field in {"deps", "public_deps"}:
                values = [targets[edge]["name"] for edge in values]
            if field == "headers":
                values = [header_pattern(path, row["public_includes"]) for path in values]
            if field in {"sources", "exclude_sources", "headers"}:
                values = [path.replace("**/", "**") for path in values]
            if field in {"sources", "exclude_sources", "headers", "public_includes", "private_includes"}:
                values = [(workspace / value).as_posix() for value in values]
            if values:
                lines.append(call(function, *values, settings="{public = true}" if public else None))
        bindings = [binding for dep in selected["dependencies"]["host"] for binding in dep["bindings"]
                    if binding["target"] == key]
        if bindings:
            lines.append(call("set_values", "almond.conan.components",
                              *dict.fromkeys(binding["selector"] for binding in bindings)))
        public = [binding["selector"] for binding in bindings if binding["visibility"] == "public"]
        if public:
            lines.append(call("set_values", "almond.managed.public_components", *dict.fromkeys(public)))
        attached = {name: rule for name, rule in extensions.items() if key in rule["targets"]}
        for name, rule in attached.items():
            generated = builddir / "gen" / row["name"] / name
            prefix = f"almond.extension.{name}"
            lines.append(call("set_values", f"{prefix}.directory", generated.as_posix()))
            inputs = dict.fromkeys(path.as_posix() for pattern in rule["inputs"] for path in sorted(workspace.glob(pattern))
                                   if path.is_file() and path.resolve().is_relative_to(workspace))
            if inputs:
                lines.append(call("set_values", f"{prefix}.inputs", *inputs))
            if rule["outputs"]:
                lines.append(call("set_values", f"{prefix}.outputs", *rule["outputs"]))
            outputs = [(generated / source).as_posix() for source in rule["outputs"]
                       if Path(source).suffix in COMPILE_SOURCES]
            if outputs:
                lines.append(call("add_files", *outputs, settings="{always_added = true}"))
        lines.append(call("add_rules", "almond.conan", "almond.managed", *(rule["symbol"] for rule in attached.values())))
        lines.append(call("set_values", "almond.managed.kind", kind))
        if attached:
            lines.append(call("set_values", "almond.managed.extensions", *attached.keys()))
        if row["public_deps"]:
            lines.append(call("set_values", "almond.managed.public_deps", *(targets[edge]["name"] for edge in
                                                                          row["public_deps"])))
        if row["public_defines"]:
            lines.append(call("set_values", "almond.managed.public_defines", *row["public_defines"]))
        if row["kind"] == "test":
            lines.append(call("add_tests", "smoke"))
        lines.append("target_end()\n")
    return "\n".join(lines)
