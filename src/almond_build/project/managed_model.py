"""Read and resolve the portable project model used by all native adapters."""

import re
import runpy
import tomllib
from pathlib import Path, PurePosixPath


BACKENDS = ("xmake", "bazel")
MANIFEST_SCHEMA = 2
MANIFEST_SCHEMAS = (1, MANIFEST_SCHEMA)
BASE_MODES = ("debug", "release-debug-info", "release")
ARTIFACTS = ("header-only", "static", "shared", "library", "executable", "test")
IDENTIFIER = re.compile(r"[a-z][a-z0-9_.-]*\Z")
REFERENCE = re.compile(r"[a-z0-9][a-z0-9_+.-]*/[^\r\n/]+(?:@[^\r\n/]+/[^\r\n/]+)?\Z")
FILES = ("sources", "exclude_sources", "headers", "public_includes", "private_includes", "resources")
INTERFACE = ("public_defines", "private_defines", "deps", "public_deps", "syslinks", "cflags", "cxxflags")
ATTRIBUTES = (*FILES, *INTERFACE)
BAZEL_RUNFILES_VARIABLES = {"RUNFILES_DIR", "RUNFILES_MANIFEST_FILE", "RUNFILES_MANIFEST_ONLY"}


def fail(field, message):
    raise ValueError(f"{field}: {message}")


def table(value, field, keys=None):
    if not isinstance(value, dict):
        fail(field, "expected a table")
    if keys is not None and (unknown := value.keys() - set(keys)):
        fail(field, f"unknown fields {', '.join(sorted(unknown))}")
    return value


def text(value, field):
    if not isinstance(value, str) or not value.strip() or any(char in value for char in "\0\r\n"):
        fail(field, "expected a non-empty single-line string")
    return value


def profile_ide_name(row, field):
    if "ide_name" not in row:
        return None
    field = f"{field}.ide_name"
    name = text(row["ide_name"], field)
    if name != name.strip() or not name.isprintable() or any(char in name for char in '"|=;<>:/\\$%@*?'):
        fail(field, "expected a solution configuration name without surrounding spaces or reserved characters")
    return name


def identifier(value, field):
    if not IDENTIFIER.fullmatch(text(value, field)):
        fail(field, "expected a lower-case identifier")
    return value


def array(value, field):
    if not isinstance(value, list):
        fail(field, "expected an array")
    return value


def strings(value, field):
    items = [text(item, field) for item in array(value, field)]
    if len(set(items)) != len(items):
        fail(field, "contains a duplicate")
    return items


def choice(value, options, field):
    if not any(type(item) is type(value) and item == value for item in options):
        fail(field, f"expected one of {', '.join(map(str, options))}, got {value!r}")
    return value


def default_profile_mode(schema, name):
    if schema != 2:
        return "debug"
    if name in BASE_MODES:
        return name
    fail(f"profiles.{name}.mode", "custom profiles must declare a mode")


def relative(value, field, patterns=False):
    value = text(value, field)
    if any(part in {"", ".", ".."} for part in value.split("/")) or any(char in value for char in '\\:<>"|'):
        fail(field, f"{value!r} must be relative to the project")
    if not patterns and any(char in value for char in "*?[]"):
        fail(field, f"{value!r} must be a concrete path")
    return value


def project_relative_directory(value, field):
    return "." if value in (".", "./") else relative(value, field)


def option_value(value, option, field):
    possible = option["values"]
    if not any(type(item) is type(value) and item == value for item in possible):
        fail(field, f"{value!r} is outside the declared values {possible!r}")
    return value


def option_values(row, options, field):
    table(row, field, options)
    return {key: option_value(value, options[key], f"{field}.{key}") for key, value in row.items()}


def conditions(row, model, field):
    table(row, field, ("options", "platforms", "profiles", "backends"))
    result = {"options": option_values(row.get("options", {}), model["options"], f"{field}.options")}
    for key, allowed in (("platforms", ("windows", "linux", "macos")),
                         ("profiles", model["profiles"]), ("backends", model["project"]["backends"])):
        if key in row:
            result[key] = [choice(item, allowed, f"{field}.{key}") for item in strings(row[key], f"{field}.{key}")]
            if not result[key]:
                fail(f"{field}.{key}", "an explicitly restricted condition must have at least one value")
    return result


def attributes(row, field):
    result = {key: strings(row[key], f"{field}.{key}") for key in ATTRIBUTES if key in row}
    for key in FILES:
        for value in result.get(key, ()):
            relative(value, f"{field}.{key}", patterns=key in {"sources", "exclude_sources", "headers", "resources"})
    return result


def target_definition(key, row, model):
    field = f"targets.{key}"
    identifier(key, field)
    allowed = (*ATTRIBUTES, "kind", "name", "bazel_package", "shared_if", "when", "variants")
    table(row, field, allowed)
    kind = choice(row.get("kind"), ARTIFACTS, f"{field}.kind")
    shared = row.get("shared_if")
    if kind == "library":
        choice(shared, [name for name, value in model["options"].items() if value["values"] == [False, True]],
               f"{field}.shared_if")
    elif "shared_if" in row:
        fail(f"{field}.shared_if", "requires kind = 'library'")
    bazel_package = row.get("bazel_package", "")
    if bazel_package != "":
        relative(bazel_package, f"{field}.bazel_package")
    variants = []
    for index, variant in enumerate(array(row.get("variants", []), f"{field}.variants")):
        location = f"{field}.variants[{index}]"
        table(variant, location, (*ATTRIBUTES, "when"))
        if not variant.get("when"):
            fail(f"{location}.when", "a variant needs an explicit condition")
        variants.append({"when": conditions(variant["when"], model, f"{location}.when"),
                         **attributes(variant, location)})
    return {
        "kind": kind, "name": identifier(row.get("name", key), f"{field}.name"), "bazel_package": bazel_package,
        "shared_if": shared, "when": conditions(row.get("when", {}), model, f"{field}.when"),
        "variants": variants, **attributes(row, field),
    }


def requirements(dependencies, model):
    table(dependencies, "dependencies", ("host", "build", "options"))
    result = {"host": [], "build": [], "options": {}}
    for context in ("host", "build"):
        field = f"dependencies.{context}"
        names = set()
        for index, row in enumerate(array(dependencies.get(context, []), field)):
            location = f"{field}[{index}]"
            table(row, location, ("reference", "when", "bindings") if context == "host" else ("reference", "when"))
            reference = text(row.get("reference"), f"{location}.reference")
            if not REFERENCE.fullmatch(reference):
                fail(f"{location}.reference", "expected a Conan reference")
            name = reference.split("/", 1)[0]
            if name in names:
                fail(location, f"duplicate {context} requirement {name}")
            names.add(name)
            when = conditions(row.get("when", {}), model, f"{location}.when")
            if "backends" in when:
                fail(f"{location}.when", "Conan requirements must share a resolution across backends")
            bindings = []
            seen = set()
            for binding in array(row.get("bindings", []), f"{location}.bindings"):
                table(binding, f"{location}.bindings", ("target", "component", "visibility"))
                target = choice(binding.get("target"), model["targets"], f"{location}.bindings.target")
                component = binding.get("component")
                if component is not None:
                    identifier(component, f"{location}.bindings.component")
                if (target, component) in seen:
                    fail(f"{location}.bindings", f"duplicate component binding on {target}")
                seen.add((target, component))
                bindings.append({"target": target, "selector": f"{name}::{component}" if component else name,
                                 "component": component, "visibility": choice(binding.get("visibility", "private"),
                                                                               ("public", "private"), location)})
            result[context].append({"reference": reference, "when": when, "bindings": bindings})
    for key, value in table(dependencies.get("options", {}), "dependencies.options").items():
        if ":" not in key or type(value) not in (str, bool, int):
            fail(f"dependencies.options.{key}", "expected a scoped Conan option and scalar value")
        result["options"][key] = value
    return result


def bazel_extension_path(root, path, model):
    source = PurePosixPath(path)
    managed = {target["bazel_package"] for target in model["targets"].values()} | {""}
    for parent in source.parents:
        package = "" if parent.as_posix() == "." else parent.as_posix()
        build = next((name for name in ("BUILD.bazel", "BUILD") if (root / parent / name).is_file()), None)
        if package in managed or build:
            return f"//{package}:{source.relative_to(parent).as_posix()}", (
                None if package in managed else (parent / build).as_posix()
            )


def extension_declarations(data):
    """Return each extension's source field and attributes with an explicit backend."""
    sections = [("extensions", data.get("extensions", {}), None)]
    for backend in (*BACKENDS, "conan"):
        section = table(data.get(backend, {}), backend)
        sections.append((f"{backend}.extensions", section.get("extensions", {}), backend))

    declarations = {}
    for section, rows, backend in sections:
        for name, row in table(rows, section).items():
            field = f"{section}.{name}"
            identifier(name, field)
            table(row, field)
            if name in declarations:
                previous = declarations[name][0]
                fail(field, f"duplicate extension {name!r}, already declared at {previous}")
            if backend is not None:
                if "backend" in row:
                    fail(f"{field}.backend", "the containing table already selects the backend")
                row = {"backend": backend, **row}
            declarations[name] = (field, row)
    return declarations


def extensions(root, declarations, model):
    result = {}
    # Native execution already reads model.json in name order. Use the same
    # sequence when generating the Bazel load statements.
    for name, (field, row) in sorted(declarations.items()):
        table(row, field, ("backend", "path", "symbol", "stage", "targets", "when", "inputs", "outputs",
                           "sources", "resources"))
        backend = choice(row.get("backend"), ("conan", *model["project"]["backends"]), f"{field}.backend")
        path = relative(row.get("path"), f"{field}.path")
        source = (root / path).resolve()
        if not source.is_relative_to(root) or not source.is_file():
            fail(f"{field}.path", f"{path} does not name a file in the project")
        extension = {"conan": ".py", "xmake": ".lua", "bazel": ".bzl"}[backend]
        if not path.endswith(extension):
            fail(f"{field}.path", f"expected a {extension} file")
        stage = choice(row.get("stage", {"conan": "package", "xmake": "build", "bazel": "declare"}[backend]),
                       {"conan": ("generate", "package"), "xmake": ("build",), "bazel": ("declare",)}[backend],
                       f"{field}.stage")
        symbol = text(row.get("symbol"), f"{field}.symbol")
        if not re.fullmatch(r"[a-zA-Z_][\w.-]*", symbol) or (backend != "xmake" and not symbol.isidentifier()):
            fail(f"{field}.symbol", "invalid native symbol")
        inputs = [relative(value, f"{field}.inputs", patterns=True)
                  for value in strings(row.get("inputs", []), f"{field}.inputs")]
        files = [relative(value, f"{field}.outputs") for value in strings(row.get("outputs", []), f"{field}.outputs")]
        if backend == "bazel" and files:
            fail(f"{field}.outputs", "use sources and resources labels for a Bazel rule")
        targets = [choice(value, model["targets"], f"{field}.targets")
                   for value in strings(row.get("targets", []), f"{field}.targets")]
        outputs = {key: strings(row.get(key, []), f"{field}.{key}") for key in ("sources", "resources")}
        if backend != "bazel" and any(outputs.values()):
            fail(field, "sources and resources labels apply to Bazel extensions")
        for label in outputs["sources"] + outputs["resources"]:
            if not re.fullmatch(r"//(?:[a-zA-Z0-9_./-]*):[a-zA-Z0-9_.+-]+", label):
                fail(field, f"{label!r} must be an absolute workspace label")
        if backend != "conan" and not targets:
            fail(f"{field}.targets", "a native rule needs at least one target")
        result[name] = {"backend": backend, "path": path, "symbol": symbol, "stage": stage,
                        "targets": targets, "inputs": inputs, "outputs": files,
                        "when": conditions(row.get("when", {}), model,
                                                                               f"{field}.when"), **outputs}
        if backend == "bazel":
            label, build = bazel_extension_path(root, path, model)
            result[name].update(label=label, build_file=build)
    return result


def parse_model(root, data):
    root = root.resolve()
    table(data, "almond.toml")
    if __package__:
        from .tool_settings import split_settings
    else:
        split_settings = runpy.run_path(str(Path(__file__).with_name("tool_settings.py")))["split_settings"]
    data, _ = split_settings(data)
    schema = choice(data.get("schema"), MANIFEST_SCHEMAS, "schema")
    fields = ("schema", "project", "package", "profiles", "options", "targets", "dependencies", "extensions",
              "xmake", "bazel", "conan")
    table(data, "almond.toml", (*fields, "launch", "ide") if schema == MANIFEST_SCHEMA else fields)
    for backend in ("xmake", "conan"):
        table(data.get(backend, {}), backend, ("extensions",))
    bazel = table(data.get("bazel", {}), "bazel", ("extensions", "modules"))
    project = table(data.get("project"), "project", ("backends", "backend", "cppstd", "default_profile"))
    backends = strings(project.get("backends", []), "project.backends")
    if not backends:
        fail("project.backends", "enable at least one backend")
    for backend in backends:
        choice(backend, BACKENDS, "project.backends")
    model = {"schema": schema, "project": {
        "backends": backends, "backend": choice(project.get("backend", backends[0]), backends, "project.backend"),
        "cppstd": choice(project.get("cppstd", 20), (20, 23), "project.cppstd"),
        "default_profile": project.get("default_profile", "debug"),
    }, "options": {}, "profiles": {}}
    for key, row in table(data.get("options", {}), "options").items():
        field = f"options.{key}"
        identifier(key, field)
        if type(row) is bool:
            model["options"][key] = {"default": row, "values": [False, True]}
        else:
            table(row, field, ("default", "values"))
            values = strings(row.get("values"), f"{field}.values")
            model["options"][key] = {"values": values, "default": choice(row.get("default"), values, field)}
    for key, row in table(data.get("profiles"), "profiles").items():
        field = f"profiles.{key}"
        identifier(key, field)
        table(row, field, ("compiler", "cppstd", "mode", "runtime", "platform", "arch", "options", "ide_name"))
        profile_ide_name(row, field)
        mode = text(row["mode"], f"{field}.mode") if "mode" in row else default_profile_mode(schema, key)
        model["profiles"][key] = {
            "compiler": text(row.get("compiler", "msvc"), f"{field}.compiler"),
            "cppstd": choice(row.get("cppstd", model["project"]["cppstd"]), (20, 23), f"{field}.cppstd"),
            "mode": mode,
            "runtime": choice(row.get("runtime"), (None, "dynamic", "static"), f"{field}.runtime"),
            "platform": choice(row.get("platform", "windows"), ("windows", "linux", "macos"), f"{field}.platform"),
            "arch": text(row.get("arch", "x86_64"), f"{field}.arch"),
            "options": option_values(row.get("options", {}), model["options"], f"{field}.options"),
        }
    choice(model["project"]["default_profile"], model["profiles"], "project.default_profile")
    model["targets"] = {key: target_definition(key, row, model) for key, row in
                        table(data.get("targets"), "targets").items()}
    package = table(data.get("package"), "package", ("name", "version", "backend", "main_target", "components"))
    main = choice(package.get("main_target"), model["targets"], "package.main_target")
    version = text(package.get("version"), "package.version")
    if not re.fullmatch(r"[0-9a-zA-Z][0-9a-zA-Z_.+-]*", version):
        fail("package.version", "expected a Conan version")
    model["package"] = {
        "name": identifier(package.get("name"), "package.name"), "version": version, "main_target": main,
        "backend": choice(package.get("backend", model["project"]["backend"]), backends, "package.backend"),
        "components": [choice(key, model["targets"], "package.components") for key in
                       strings(package.get("components", [main]), "package.components")],
    }
    if main not in model["package"]["components"]:
        fail("package.components", "must include the main target")
    for backend in backends:
        names = set()
        for target in model["targets"].values():
            name = (target["bazel_package"] if backend == "bazel" else "", target["name"])
            if name in names:
                fail("targets", f"duplicate {backend} target {target['name']}")
            names.add(name)
    for key, target in model["targets"].items():
        for scope in (target, *target["variants"]):
            for edge in scope.get("deps", []) + scope.get("public_deps", []):
                choice(edge, model["targets"], f"targets.{key}.deps")
    model["dependencies"] = requirements(data.get("dependencies", {}), model)
    declarations = extension_declarations(data)
    model["extensions"] = extensions(root, declarations, model)
    model["bazel"] = {"modules": {identifier(key, "bazel.modules"): text(version, f"bazel.modules.{key}") for
                                  key, version in table(bazel.get("modules", {}), "bazel.modules").items()}}
    if schema == MANIFEST_SCHEMA:
        model["launch"] = launch_definitions(data.get("launch", {}), model["targets"])
        ide = table(data.get("ide", {}), "ide", ("solution_dir",))
        if "solution_dir" in ide:
            model["ide"] = {"solution_dir": project_relative_directory(ide["solution_dir"], "ide.solution_dir")}
    for profile in model["profiles"]:
        for backend in backends:
            resolve_model(model, profile, backend, extension_locations=declarations)
    return model


def launch_definitions(rows, targets):
    launches = {}
    for key, row in table(rows, "launch").items():
        field = f"launch.{key}"
        identifier(key, field)
        table(row, field, ("target", "working_dir", "args", "env"))
        target = choice(row.get("target"), targets, f"{field}.target")
        directory = project_relative_directory(row.get("working_dir", "."), f"{field}.working_dir")
        arguments = array(row.get("args", []), f"{field}.args")
        for index, value in enumerate(arguments):
            if not isinstance(value, str) or any(char in value for char in "\0\r\n"):
                fail(f"{field}.args[{index}]", "expected a single-line string")
        launches[key] = {"target": target, "working_dir": directory, "args": arguments}
        if "env" in row:
            launches[key]["env"] = launch_environment(row["env"], f"{field}.env")
    return launches


def launch_environment(row, field):
    result = {}
    for name, value in table(row, field).items():
        key = f"{field}.{name}"
        if not name or not name.isprintable() or name != name.strip() or "=" in name:
            fail(key, "expected an environment variable name")
        normalized = name.upper()
        if normalized in BAZEL_RUNFILES_VARIABLES:
            fail(key, "reserved for Bazel runfiles")
        if normalized in result:
            fail(key, "duplicate Windows environment variable name (case insensitive)")
        if not isinstance(value, str) or re.search(r"[\x00-\x08\x0a-\x1f\ufffe\uffff]", value):
            fail(key, "expected a single-line string")
        result[normalized] = value
    return result


def load_model(root):
    root = Path(root)
    try:
        with (root / "almond.toml").open("rb") as stream:
            return parse_model(root, tomllib.load(stream))
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"almond.toml: {error}") from error


def matches(condition, context):
    for key, field in (("platforms", "platform"), ("profiles", "profile"), ("backends", "backend")):
        if key in condition and context[field] not in condition[key]:
            return False
    return all(context["options"][key] == value for key, value in condition.get("options", {}).items())


def resolve_model(model, profile=None, backend=None, overrides=None, *, extension_locations=None):
    project = model["project"]
    profile = choice(profile or project["default_profile"], model["profiles"], "profile")
    backend = choice(backend or project["backend"], project["backends"], "backend")
    settings = model["profiles"][profile]
    options = {key: row["default"] for key, row in model["options"].items()}
    options.update(settings["options"])
    options.update(option_values(overrides or {}, model["options"], "options"))
    context = {**settings, "profile": profile, "backend": backend, "options": options}
    targets = {}
    for key, row in model["targets"].items():
        if not matches(row["when"], context):
            continue
        scopes = [row, *(variant for variant in row["variants"] if matches(variant["when"], context))]
        fields = {field: list(dict.fromkeys(item for scope in scopes for item in scope.get(field, ())))
                  for field in ATTRIBUTES}
        kind = row["kind"]
        if kind == "library":
            kind = "shared" if options[row["shared_if"]] else "static"
        targets[key] = {"name": row["name"], "kind": kind, "bazel_package": row["bazel_package"], **fields}
    if model["package"]["main_target"] not in targets:
        fail("package.main_target", f"target is disabled for {backend}/{profile}")
    ordered = []
    active = set()
    done = set()

    def visit(key):
        if key in active:
            fail(f"targets.{key}.deps", f"dependency cycle for {backend}/{profile}")
        if key in done:
            return
        active.add(key)
        for edge in targets[key]["deps"] + targets[key]["public_deps"]:
            if edge not in targets:
                fail(f"targets.{key}.deps", f"{edge} is disabled for {backend}/{profile}")
            visit(edge)
        active.remove(key)
        done.add(key)
        ordered.append(key)

    for target in targets:
        visit(target)
    for key in ordered:
        target = targets[key]
        runtime = []
        for dependency in target["deps"] + target["public_deps"]:
            edge = targets[dependency]
            if edge["kind"] == "shared":
                runtime.append(dependency)
            runtime.extend(edge["runtime_deps"])
        target["runtime_deps"] = list(dict.fromkeys(runtime))
    dependencies = {key: [row for row in model["dependencies"][key] if matches(row["when"], context)]
                    for key in ("host", "build")}
    selected_extensions = {key: row for key, row in model["extensions"].items()
                           if row["backend"] in {"conan", backend} and matches(row["when"], context)}
    if backend == "bazel":
        managed_labels = {f"//{row['bazel_package']}:{row['name']}" for row in targets.values()}
        attached = set()
        for key, extension in selected_extensions.items():
            if extension["backend"] != "bazel":
                continue
            field = extension_locations[key][0] if extension_locations else f"extensions.{key}"
            for target in (key for key in extension["targets"] if key in targets):
                for label in extension["sources"] + extension["resources"]:
                    row = targets[target]
                    destination = f"//{row['bazel_package']}:{row['name']}"
                    if label == destination or (label in extension["sources"] and label in managed_labels):
                        fail(field, f"{label} conflicts with a managed label on target {target}")
                    if (target, label) in attached:
                        fail(field, f"{label} is already attached to target {target}")
                    attached.add((target, label))
    return {"configuration": context, "targets": {key: targets[key] for key in ordered},
            "dependencies": dependencies, "extensions": selected_extensions,
            "components": [key for key in model["package"]["components"] if key in targets]}
