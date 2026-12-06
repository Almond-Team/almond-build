"""Discover a workspace and prepare its selected Conan host/build profiles."""

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

from almond_build.integrations.configuration import MODES, configuration, discover_profile_environment, write_profiles, write_text
from almond_build.integrations.instrumentation import DIAGNOSTIC_MODES
from .managed_guard import verify_generated
from .managed_model import BASE_MODES, parse_model, profile_ide_name, resolve_model
from .tool_settings import PROJECT_CONFIG, ToolSettings, read_document
from almond_build.integrations.tools import DEFAULT_MANIFEST, read_manifest
from almond_build.integrations.windows import SetupError

CONFIG_NAME = PROJECT_CONFIG
BACKENDS = ("xmake", "bazel")
STANDARDS = (20, 23)
KINDS = ("app", "library")
COMPILERS = ("msvc", "clang-cl")
RUNTIMES = ("dynamic", "static")
PROFILE_MODES = (*MODES, *DIAGNOSTIC_MODES)
PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")


def workspace_root(start=None, *, required=True):
    start = (start or Path.cwd()).resolve()
    for candidate in (start, *start.parents):
        if (candidate / CONFIG_NAME).is_file():
            return candidate
    if required:
        raise SetupError(f"No {CONFIG_NAME} found from {start}. Run almond project init or project adopt.")
    return None


def _choice(key, value, allowed):
    if value not in allowed:
        options = ", ".join(map(str, allowed))
        raise SetupError(f"Invalid {key} {value!r}. Expected {options}.")
    return value


@dataclass(frozen=True)
class Profile:
    compiler: str
    cppstd: int
    mode: str
    runtime: str | None = None

    @classmethod
    def from_table(cls, table, cppstd):
        return cls(
            _choice("compiler", table.get("compiler", "msvc"), COMPILERS),
            _choice("cppstd", table.get("cppstd", cppstd), STANDARDS),
            _choice("mode", table.get("mode", "debug"), PROFILE_MODES),
            _choice("runtime", table.get("runtime"), (*RUNTIMES, None)),
        )


@dataclass(frozen=True)
class Project:
    root: Path
    name: str
    backend: str
    cppstd: int
    kind: str
    default_profile: str
    profiles: dict[str, Profile]
    managed_requirements: bool
    manifest: dict | None = None
    ide_names: dict[str, str] = field(default_factory=dict)
    tools: ToolSettings = field(default_factory=ToolSettings)

    @classmethod
    def load(cls, start=None, backend=None):
        root = workspace_root(start)
        document = read_document(root / CONFIG_NAME)
        tools = ToolSettings.from_document(root, document)
        if "schema" in document:
            model = parse_model(root, document)
            settings = model["project"]
            package = model["package"]
            target = model["targets"][package["main_target"]]
            project = cls(
                root, package["name"], settings["backend"], settings["cppstd"],
                "app" if target["kind"] in {"executable", "test"} else "library",
                settings["default_profile"],
                {name: Profile.from_table(row, settings["cppstd"]) for name, row in model["profiles"].items()},
                True, model, _ide_names(document["profiles"]), tools,
            )
            return project.for_backend(backend)
        row = document.get("project", {})
        tables = document.get("profiles", {})
        dependencies = document.get("dependencies", {})
        if not all(isinstance(table, dict) for table in (row, tables, dependencies)):
            raise SetupError(f"Expected project, profiles and dependencies tables in {root / CONFIG_NAME}.")
        name = row.get("name")
        if not isinstance(name, str) or not name:
            raise SetupError(f"Project name is missing from {root / CONFIG_NAME}.")
        default_backend = _choice("backend", row.get("backend"), BACKENDS)
        cppstd = _choice("cppstd", row.get("cppstd", 20), STANDARDS)
        kind = _choice("kind", row.get("kind", "app"), KINDS)
        profiles = {}
        for key, table in tables.items():
            if not PROFILE_NAME.fullmatch(key) or not isinstance(table, dict):
                raise SetupError(f"Invalid profile table {key!r} in {root / CONFIG_NAME}.")
            profiles[key] = Profile.from_table(table, cppstd)
        default = _choice("default profile", row.get("default_profile", "debug"), profiles)
        managed = dependencies.get("managed", False)
        if type(managed) is not bool:
            raise SetupError(f"dependencies.managed must be true or false in {root / CONFIG_NAME}.")
        return cls(root, name, default_backend, cppstd, kind, default, profiles, managed,
                   ide_names=_ide_names(tables), tools=tools).for_backend(backend)

    @property
    def backends(self):
        return tuple(self.manifest["project"]["backends"]) if self.manifest else (self.backend,)

    def for_backend(self, backend=None):
        if backend is None or backend == self.backend:
            return self
        _choice("backend enabled for this project", backend, self.backends)
        return replace(self, backend=backend)

    def profile(self, name=None):
        name = name or self.default_profile
        _choice("profile", name, self.profiles)
        return name, self.profiles[name]

    def prepare(self, name=None, overrides=None):
        name, profile = self.profile(name)
        if self.backend == "bazel":
            output_root = self.tools.select("bazel.output_root")
            if output_root is not None and output_root.is_relative_to(self.root):
                source = self.tools.sources["bazel.output_root"]
                raise SetupError(f"{source}: bazel.output_root {output_root} must be outside the project.")
        managed = None
        if self.manifest:
            managed = resolve_model(self.manifest, name, self.backend)["configuration"]
            if (managed["platform"], managed["arch"]) != ("windows", "x86_64"):
                raise SetupError(f"Profile {name} has no prepared CLI toolchain for "
                                 f"{managed['platform']}/{managed['arch']}.")
            generated = verify_generated(self.root)
        manifest = read_manifest(DEFAULT_MANIFEST)
        windows = discover_profile_environment(self.tools.windows_options(overrides), manifest)
        selected = configuration(windows, profile.compiler, profile.cppstd, profile.mode, profile.runtime)
        if managed is not None:
            lock = self.root / "conan.lock"
            selected["managed"] = {
                "profile": name, "backend": self.backend, "package": self.name, "options": managed["options"],
                "generated": generated, "conan_lock": hashlib.sha256(lock.read_bytes()).hexdigest() if lock.is_file()
                else None,
            }
            prefix, toolchain_key = selected["key"].rsplit("-", 1)
            identity = json.dumps(selected["managed"], sort_keys=True, separators=(",", ":"))
            digest = hashlib.sha256(f"{toolchain_key}\0{identity}".encode()).hexdigest()[:16]
            selected["key"] = f"{prefix}-{digest}"
        declarations = self.root / "almond-requires.json"
        if managed is None and declarations.is_file():
            options = json.loads(declarations.read_text(encoding="utf-8")).get("options")
            if options:
                options_key = json.dumps(options, sort_keys=True, separators=(",", ":"))
                prefix, toolchain_key = selected["key"].rsplit("-", 1)
                digest = hashlib.sha256(f"{toolchain_key}\0{options_key}".encode()).hexdigest()[:16]
                selected["key"] = f"{prefix}-{digest}"
        files = write_profiles(self.root / "build/conan" / self.backend, selected, windows)
        return {"configuration": selected, "profiles": files}


def _ide_names(profiles):
    # Keep display names outside the generated build model and its preparation key.
    return {key: name for key, row in profiles.items() if (name := profile_ide_name(row, f"profiles.{key}"))}


def create_config(root, name, backend, cppstd, kind):
    root.mkdir(parents=True, exist_ok=True)
    path = root / CONFIG_NAME
    project = (
        "[project]\n"
        f"name = {json.dumps(name, ensure_ascii=False)}\n"
        f'backend = "{backend}"\n'
        f"cppstd = {cppstd}\n"
        f'kind = "{kind}"\n'
        'default_profile = "debug"\n'
    )
    profiles = "".join(f'\n[profiles.{mode}]\nmode = "{mode}"\n' for mode in BASE_MODES)
    try:
        with path.open("x", encoding="utf-8", newline="\n") as file:
            file.write(project + profiles)
    except FileExistsError:
        pass
    return Project.load(root)


def add_profile(project, name, profile):
    if not PROFILE_NAME.fullmatch(name):
        raise SetupError(f"Invalid profile name {name!r}.")
    if name in project.profiles:
        if project.profiles[name] == profile:
            return
        raise SetupError(f"Profile {name!r} already exists with different settings.")
    path = project.root / CONFIG_NAME
    text = path.read_text(encoding="utf-8")
    lines = [
        f"[profiles.{name}]", f'compiler = "{profile.compiler}"',
        f"cppstd = {profile.cppstd}", f'mode = "{profile.mode}"',
    ]
    if profile.runtime:
        lines.append(f'runtime = "{profile.runtime}"')
    updated = text.rstrip() + "\n\n" + "\n".join(lines) + "\n"
    document = tomllib.loads(updated)
    if project.manifest:
        parse_model(project.root, document)
    write_text(path, updated)


def set_default_profile(project, name):
    project.profile(name)
    if name == project.default_profile:
        return
    path = project.root / CONFIG_NAME
    contents = path.read_text(encoding="utf-8")
    section = re.search(r"(?m)^\[project\][^\n]*\n[^\[]*", contents)
    if section is None:
        raise SetupError(f"Expected a [project] table in {path}.")
    default = f'default_profile = "{name}"'
    block, count = re.subn(r"(?m)^default_profile[ \t]*=[^#\n]*", default + " ", section[0], count=1)
    if not count:
        end = block.index("\n")
        block = block[:end + 1] + default + "\n" + block[end + 1:]
    updated = contents[:section.start()] + block + contents[section.end():]
    if tomllib.loads(updated)["project"]["default_profile"] != name:
        raise SetupError(f"Could not set the default profile in {path}.")
    write_text(path, updated)


def enable_managed_requirements(project):
    root = project.root
    recipe = root / "conanfile.py"
    declarations = root / "almond-requires.json"
    if not recipe.is_file() or declarations.name not in recipe.read_text(encoding="utf-8"):
        raise SetupError(f"The recipe must read {declarations.name} before enabling managed requirements.")
    if not declarations.is_file():
        raise SetupError(f"Missing managed declarations: {declarations}.")
    data = json.loads(declarations.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(data.get(key), list) for key in ("host", "build")):
        raise SetupError(f"Expected host and build requirement arrays in {declarations}.")
    if project.managed_requirements:
        return project
    path = root / CONFIG_NAME
    contents = path.read_text(encoding="utf-8")
    section = re.search(r"(?m)^\[dependencies\][ \t]*(?:#.*)?\n(?:(?!^\[).)*", contents, re.DOTALL)
    if section is None:
        updated = contents.rstrip() + "\n\n[dependencies]\nmanaged = true\n"
    else:
        block, count = re.subn(r"(?m)^managed[ \t]*=[^#\n]*", "managed = true ", section[0], count=1)
        if not count:
            end = block.index("\n")
            block = block[:end + 1] + "managed = true\n" + block[end + 1:]
        updated = contents[:section.start()] + block + contents[section.end():]
    if tomllib.loads(updated)["dependencies"]["managed"] is not True:
        raise SetupError(f"Could not enable managed requirements in {path}.")
    write_text(path, updated)
    return Project.load(root)
