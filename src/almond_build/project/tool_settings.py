"""Read tool settings separately from the portable build model."""

import tomllib
from argparse import Namespace
from dataclasses import dataclass, field
from pathlib import Path


PROJECT_CONFIG = "almond.toml"
LOCAL_CONFIG = "almond.local.toml"
TOOL_NAMES = ("xmake", "bazel", "bazelisk", "clang-format", "clang-tidy", "doxygen", "ruff", "stylua",
              "buildifier", "slangc", "bencher", "sccache", "ccache")
SETTINGS = {
    "xmake": {
        "jobs": int, "link_jobs": int, "verbose": bool, "output_root": Path,
        "cache": {"enabled": bool, "directory": Path},
    },
    "bazel": {"jobs": int, "repository_cache": Path, "output_root": Path, "package_cache_root": Path},
    "conan": {"default_remote": str},
    "toolchain": dict.fromkeys(("vs_root", "clang_cl", "sdk_root"), Path),
    "tools": {name: {"path": Path} for name in TOOL_NAMES},
    "quality": dict.fromkeys(("clang_format_config", "clang_tidy_config", "ruff_config", "stylua_config",
                              "doxygen_config"), Path),
}
PORTABLE_FIELDS = {"xmake": {"extensions"}, "bazel": {"extensions", "modules"}, "conan": {"extensions"}}


def invalid(source, key, reason):
    raise ValueError(f"{source}: {key}: {reason}")


def read_settings(row, schema, source, prefix, selected, *, allow_unknown=False):
    if not isinstance(row, dict):
        invalid(source, prefix, "expected a table")
    remaining = {}
    for key, value in row.items():
        name = f"{prefix}.{key}"
        if key not in schema:
            if not allow_unknown:
                invalid(source, name, "unknown tool setting")
            remaining[key] = value
            continue
        kind = schema[key]
        if isinstance(kind, dict):
            read_settings(value, kind, source, name, selected)
            continue
        if kind is int and (type(value) is not int or value <= 0):
            invalid(source, name, "expected a positive integer")
        if kind is bool and type(value) is not bool:
            invalid(source, name, "expected true or false")
        if kind in (Path, str) and (
            not isinstance(value, str) or not value.strip() or any(char in value for char in "\0\r\n")
        ):
            invalid(source, name, "expected a non-empty single-line path" if kind is Path else
                    "expected a non-empty single-line string")
        selected[name] = (kind, value)
    return remaining


def split_settings(document, source=PROJECT_CONFIG, *, local=False):
    """Return the build declarations and recognised execution settings separately."""
    project = dict(document)
    selected = {}
    if local and (unsupported := project.keys() - SETTINGS.keys()):
        invalid(source, min(unsupported), "only tool settings can be overridden locally")
    for section, schema in SETTINGS.items():
        if section not in project:
            continue
        row = project.pop(section)
        if not isinstance(row, dict):
            invalid(source, section, "expected a table")
        build_fields = PORTABLE_FIELDS.get(section, ())
        if local and (unsupported := row.keys() & build_fields):
            invalid(source, f"{section}.{min(unsupported)}", "only tool settings can be overridden locally")
        portable = {key: value for key, value in row.items() if key in build_fields}
        settings = {key: value for key, value in row.items() if key not in portable}
        native_fields = not local and "schema" not in document and section in PORTABLE_FIELDS
        remaining = read_settings(settings, schema, source, section, selected, allow_unknown=native_fields)
        if portable or remaining:
            project[section] = portable | remaining
    return project, selected


def read_document(path):
    try:
        with path.open("rb") as stream:
            return tomllib.load(stream)
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{path.name}: {error}") from error


def read_local_settings(root):
    path = root / LOCAL_CONFIG
    if not path.exists():
        return {}
    return split_settings(read_document(path), LOCAL_CONFIG, local=True)[1]


def xmake_flags(settings, operation, *, cache_enabled=None):
    flags = []
    if operation in {"build", "test"} and (jobs := settings.select("xmake.jobs")) is not None:
        flags.append(f"--jobs={jobs}")
    if operation == "build" and (jobs := settings.select("xmake.link_jobs")) is not None:
        flags.append(f"--linkjobs={jobs}")
    if operation in {"f", "config", "build"} and settings.select("xmake.verbose"):
        flags.append("-v")
    if operation in {"f", "config"}:
        enabled = settings.select("xmake.cache.enabled", explicit=cache_enabled)
        if enabled is not None:
            flags.append("--ccache=y" if enabled else "--ccache=n")
        if (directory := settings.select("xmake.cache.directory")) is not None:
            flags.append(f"--ccachedir={directory}")
    return flags


def bazel_flags(settings, operation):
    flags = []
    if operation in {"build", "test", "run"} and (jobs := settings.select("bazel.jobs")) is not None:
        flags.append(f"--jobs={jobs}")
    if operation in {"build", "test", "run", "query", "aquery", "cquery", "info", "mod"}:
        if (cache := settings.select("bazel.repository_cache")) is not None:
            flags.append(f"--repository_cache={cache}")
    return flags


@dataclass(frozen=True)
class ToolSettings:
    values: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)

    @classmethod
    def from_document(cls, root, document):
        _, selected = split_settings(document)
        local = read_local_settings(root)
        sources = dict.fromkeys(selected, PROJECT_CONFIG) | dict.fromkeys(local, LOCAL_CONFIG)
        selected.update(local)
        return cls({name: (root / value).resolve() if kind is Path else value
                    for name, (kind, value) in selected.items()}, sources)

    def select(self, name, *, explicit=None, fallback=None):
        if explicit is not None:
            return explicit
        return self.values.get(name, fallback)

    def windows_options(self, overrides=None):
        names = ("vs_root", "msvc_toolset", "clang_cl", "sdk_root", "sdk_version")
        return Namespace(**{name: self.select(f"toolchain.{name}", explicit=getattr(overrides, name, None))
                            for name in names})
