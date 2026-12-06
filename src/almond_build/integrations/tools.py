
"""Resolve explicitly selected, managed, and installed build utilities."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from urllib.request import urlopen

from almond_build.resources import TOOLS_MANIFEST, asset_root, resource_root
from .windows import SetupError, run_tool

PROJECT_ROOT = resource_root()
DEFAULT_MANIFEST = asset_root() / TOOLS_MANIFEST
DEFAULT_CACHE = PROJECT_ROOT / "build" / "tools"
TOOL_NAMES = ("conan", "xmake", "bazelisk", "bazel")
QUALITY_TOOL_NAMES = ("doxygen", "buildifier", "stylua", "ruff")
OPTIONAL_TOOL_NAMES = ("bencher", "slangc", "sccache", "ccache")


def read_manifest(path):
    # Older source-backed IDE solutions record the previous absolute manifest path.
    if path != DEFAULT_MANIFEST and path.absolute() == PROJECT_ROOT / TOOLS_MANIFEST and not path.is_file():
        path = DEFAULT_MANIFEST
    manifest = json.loads(path.read_text(encoding="utf-8"))
    entries = manifest.get("tools")
    if not isinstance(entries, dict) or not entries or set(entries) - set(TOOL_NAMES):
        raise SetupError(f"Invalid tool list in {path}.")
    quality = manifest.get("quality_tools", {})
    if not isinstance(quality, dict) or set(quality) - set(QUALITY_TOOL_NAMES):
        raise SetupError(f"Invalid quality tool list in {path}.")
    optional = manifest.get("optional_tools", {})
    if not isinstance(optional, dict) or set(optional) - set(OPTIONAL_TOOL_NAMES):
        raise SetupError(f"Invalid optional tool list in {path}.")
    for name, entry in (entries | quality | optional).items():
        version_pattern = r"\d+\.\d+(?:\.\d+)?" if name == "slangc" else r"\d+\.\d+\.\d+"
        if not re.fullmatch(version_pattern, entry.get("version", "")):
            raise SetupError(f"{name} needs an exact version in {path}.")
        if "url" in entry or "sha256" in entry:
            if (
                urlsplit(entry.get("url", "")).scheme != "https"
                or not re.fullmatch(r"[0-9a-f]{64}", entry.get("sha256", ""))
            ):
                raise SetupError(f"{name} needs an HTTPS URL and a SHA-256 in {path}.")
        elif name in {"bazelisk", "bazel"}:
            raise SetupError(f"{name} needs a release checksum for offline identification.")
        if "archive_member" in entry and (
            not isinstance(entry["archive_member"], str)
            or not entry["archive_member"]
            or not entry.get("url")
            or not re.fullmatch(r"[0-9a-f]{64}", entry.get("executable_sha256", ""))
        ):
            raise SetupError(f"{name} needs a ZIP member and executable SHA-256 in {path}.")
        companions = entry.get("companion_files", {})
        if not isinstance(companions, dict) or companions and not entry.get("archive_member") or any(
            not re.fullmatch(r"[\w.-]+\.dll", filename, flags=re.IGNORECASE)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            for filename, digest in companions.items()
        ):
            raise SetupError(f"{name} needs SHA-256 pins for its bundled DLLs in {path}.")
    return manifest


def add_tool_arguments(parser):
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--tool", action="append", default=[], metavar="NAME=PATH",
                        help="Select an installed tool explicitly; repeat for multiple tools")


def tool_overrides(values, entries):
    overrides = {}
    for value in values:
        name, separator, path = value.partition("=")
        if not separator or name not in entries or not path or name in overrides:
            raise SetupError(f"Expected one --tool NAME=PATH per selected tool, got {value!r}.")
        overrides[name] = Path(path).resolve()
    if {"bazel", "bazelisk"} <= overrides.keys():
        raise SetupError("Select either --tool bazel=PATH or --tool bazelisk=PATH.")
    return overrides


def artifact_sha256(path):
    with path.open("rb") as binary:
        return hashlib.file_digest(binary, "sha256").hexdigest()


def executable_sha256(entry):
    return entry.get("executable_sha256", entry.get("sha256"))


def verified_cache(executable, entry):
    if not executable.is_file() or artifact_sha256(executable) != executable_sha256(entry):
        return False
    for name, digest in entry.get("companion_files", {}).items():
        path = executable.with_name(name)
        if not path.is_file() or artifact_sha256(path) != digest:
            return False
    return True


def cached_tool(cache_dir, name, entry):
    if name == "bazel":
        return bazelisk_home(cache_dir) / "downloads" / "sha256" / entry["sha256"] / "bin/bazel.exe"
    return cache_dir.resolve() / name / entry["version"] / entry["sha256"] / f"{name}.exe"


def bazelisk_home(cache_dir):
    home = os.environ.get("BAZELISK_HOME_WINDOWS") or os.environ.get("BAZELISK_HOME")
    return Path(os.path.expandvars(home)).expanduser().resolve() if home else cache_dir.resolve() / "bazelisk-home"


def bazelisk_mapping(cache_dir, entry):
    return (bazelisk_home(cache_dir) / "downloads/metadata/bazelbuild"
            / f"bazel-{entry['version']}-windows-x86_64")


def bazelisk_settings(cache_dir, entry):
    return {
        "BAZELISK_HOME_WINDOWS": str(bazelisk_home(cache_dir)),
        "USE_BAZEL_VERSION": entry["version"],
        "BAZELISK_VERIFY_SHA256": entry["sha256"],
        "BAZELISK_SKIP_WRAPPER": "true",
        "BAZELISK_BASE_URL": "",
        "BAZELISK_FORMAT_URL": "",
    }


def _scoop_target(path):
    shim = path.with_suffix(".shim")
    if shim.is_file():
        match = re.search(r'^path\s*=\s*"([^"\r\n]+)"\s*$', shim.read_text(encoding="utf-8-sig"),
                          re.MULTILINE)
        if match and Path(match[1]).is_absolute():
            return Path(match[1]).resolve()
    return path.resolve()


def _installed_version(name, entry, path):
    if not path.is_file():
        raise SetupError(f"Executable not found: {path}")
    if executable_sha256(entry) and verified_cache(path, entry):
        return entry["version"]
    if name in {"bazelisk", "bazel"}:
        # Invoking an unidentified Bazel launcher can start a download.
        raise SetupError(f"binary does not match the {name} {entry['version']} release SHA-256")
    if name == "slangc":
        version = run_tool([path, "-version"]).strip()
        if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version):
            raise SetupError(f"Cannot read the slangc version from {path}.")
        return version
    output = run_tool([path, "--version"])
    output = re.sub(r"\x1b\[[0-9;]*m", "", output)
    label = r"(?:clang-tidy|LLVM)" if name == "clang-tidy" else re.escape(name)
    banner = r"^\s*" if name == "doxygen" else rf"\b{label}\s+(?:version[:\s]+)?"
    version = re.search(rf"{banner}v?(\d+\.\d+\.\d+(?:[-+][\w.+-]+)?)",
                        output, re.IGNORECASE)
    if not version:
        raise SetupError(f"Cannot read the {name} version from {path}.")
    return version[1]


def resolve_tool(name, entry, cache_dir, override=None, *, commands=None):
    diagnostics = []
    expected = entry["version"]
    allowed = {expected, *entry.get("system_versions", [])}
    result = {"expected_version": expected, "version": None, "path": None,
              "source": None, "diagnostics": diagnostics}

    def installed(path, source):
        try:
            selected = _scoop_target(path)
            version = _installed_version(name, entry, selected)
        except (OSError, SetupError) as error:
            diagnostics.append(f"{source} {path}: {error}")
            return None
        if version not in allowed:
            diagnostics.append(f"{source} {path}: found {name} {version}, expected {expected}.")
            return None
        return {"path": str(selected), "version": version, "source": source}

    if override:
        return {**result, **(installed(override, "explicit") or {})}

    found = None
    for command in (name,) if commands is None else commands:
        path = shutil.which(command)
        found = installed(Path(path), "PATH") if path else None
        if found:
            break
    if found and name in {"bazel", "bazelisk"}:
        return {**result, **found}
    if "sha256" in entry:
        executable = cached_tool(cache_dir, name, entry)
        if executable.exists():
            if verified_cache(executable, entry):
                if name != "bazel" or _bazel_mapping_matches(cache_dir, entry):
                    source = "Bazelisk cache" if name == "bazel" else "cache"
                    return {**result, "path": str(executable), "version": expected, "source": source}
                diagnostics.append(f"Bazelisk cache has no verified version mapping for Bazel {expected}.")
            else:
                diagnostics.append(f"cache {executable}: SHA-256 mismatch for {name} {expected}.")
    if found:
        return {**result, **found}
    diagnostics.append(f"{name} {expected} is unavailable. Prepare it with bootstrap or select --tool.")
    return result


def discover_tools(entries, cache_dir, overrides):
    selected = {
        name: resolve_tool(name, entry, cache_dir, overrides.get(name))
        for name, entry in entries.items() if name not in {"bazel", "bazelisk"}
    }
    if "bazel" in entries:
        bazel = resolve_tool(
            "bazel", entries["bazel"], cache_dir, overrides.get("bazel"),
            commands=() if "bazelisk" in overrides else ("bazel",),
        )
        selected["bazel"] = bazel
        if "bazel" in overrides or bazel["source"] == "PATH":
            return selected
    if "bazelisk" in entries:
        launcher = resolve_tool(
            "bazelisk", entries["bazelisk"], cache_dir, overrides.get("bazelisk"),
            commands=("bazelisk", "bazel"),
        )
        if (
            "bazel" not in selected or launcher["path"] or "bazelisk" in overrides
            or not selected["bazel"]["path"]
        ):
            selected["bazelisk"] = launcher
    return selected


def bazel_command(selected, cache_dir, entry):
    bazel = selected.get("bazel")
    if not bazel or not bazel["path"]:
        return None
    launcher = selected.get("bazelisk")
    if launcher is not None:
        if not launcher["path"]:
            return None
        return {"kind": "bazelisk", "path": launcher["path"],
                "environment": bazelisk_settings(cache_dir, entry)}
    return {"kind": "bazel", "path": bazel["path"], "environment": {}}


def download_tool(cache_dir, name, entry):
    executable = cached_tool(cache_dir, name, entry)
    if verified_cache(executable, entry):
        return executable
    executable.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=executable.parent) as staged_directory:
        staged = Path(staged_directory) / executable.name
        member = entry.get("archive_member")
        artifact = staged.with_name("release.zip") if member else staged
        with urlopen(entry["url"], timeout=60) as source, artifact.open("wb") as target:
            shutil.copyfileobj(source, target)
        if artifact_sha256(artifact) != entry["sha256"]:
            raise SetupError(f"Downloaded {name} {entry['version']} failed SHA-256 verification.")
        if member:
            try:
                with zipfile.ZipFile(artifact) as archive:
                    members = [(member, staged)]
                    names = set(archive.namelist())
                    member_directory = PurePosixPath(member).parent
                    members.extend(
                        (dll if dll in names else str(member_directory / dll), staged.with_name(dll))
                        for dll in entry.get("companion_files", {})
                    )
                    for filename, destination in members:
                        with archive.open(filename) as source, destination.open("wb") as target:
                            shutil.copyfileobj(source, target)
            except (zipfile.BadZipFile, KeyError) as error:
                raise SetupError(f"{name} archive did not provide the expected files.") from error
            if not verified_cache(staged, entry):
                raise SetupError(f"Extracted {name} {entry['version']} failed file SHA-256 verification.")
        try:
            for dll in entry.get("companion_files", {}):
                staged.with_name(dll).replace(executable.with_name(dll))
            staged.replace(executable)
        except PermissionError:
            if not verified_cache(executable, entry):
                raise
    return executable


def _bazel_mapping_matches(cache_dir, entry):
    mapping = bazelisk_mapping(cache_dir, entry)
    return mapping.is_file() and mapping.read_bytes() == entry["sha256"].encode("ascii")


def prepare_bazel(launcher, cache_dir, entry):
    executable = cached_tool(cache_dir, "bazel", entry)
    mapping = bazelisk_mapping(cache_dir, entry)
    if mapping.exists() and not _bazel_mapping_matches(cache_dir, entry):
        raise SetupError(f"Bazelisk version mapping {mapping} conflicts with the pinned SHA-256.")
    if executable.exists() and artifact_sha256(executable) != entry["sha256"]:
        raise SetupError(f"Bazelisk cached executable {executable} failed SHA-256 verification.")
    run_tool([launcher, "--version"], environment=os.environ | bazelisk_settings(cache_dir, entry),
             timeout=180)
    if (
        not executable.is_file() or artifact_sha256(executable) != entry["sha256"]
        or not _bazel_mapping_matches(cache_dir, entry)
    ):
        raise SetupError("Bazelisk did not prepare the pinned Bazel binary in its cache.")
    return executable


def prepare_tools(entries, cache_dir, overrides, *, offline):
    selected = discover_tools(entries, cache_dir, overrides)
    for name in (*TOOL_NAMES, *QUALITY_TOOL_NAMES, *OPTIONAL_TOOL_NAMES):
        if name not in selected:
            continue
        result = selected[name]
        entry = entries[name]
        if result["path"] or name in overrides or "url" not in entry:
            continue
        if offline:
            result["diagnostics"].append(f"Offline: cache does not contain {name} {entry['version']}.")
            continue
        try:
            if name == "bazel":
                launcher = selected.get("bazelisk", {}).get("path")
                if not launcher:
                    raise SetupError("Bazel requires a verified Bazelisk launcher for preparation.")
                path = prepare_bazel(launcher, cache_dir, entry)
            else:
                path = download_tool(cache_dir, name, entry)
        except (OSError, SetupError) as error:
            result["diagnostics"].append(str(error))
        else:
            source = "Bazelisk cache" if name == "bazel" else "cache"
            result.update(path=str(path), version=entry["version"], source=source)
            result["diagnostics"] = [
                item for item in result["diagnostics"]
                if not item.startswith(f"{name} {entry['version']} is unavailable.")
            ]
    return selected


def project_tools(project, entries, cache_dir, explicit=None, *, prepare=False, offline=False):
    explicit = explicit or {}
    configured = {}
    if project:
        configured = {name: path for name in entries
                      if (path := project.tools.select(f"tools.{name}.path")) is not None}
    if "bazelisk" in explicit and "bazel" not in explicit:
        configured.pop("bazel", None)
    overrides = configured | explicit
    result = (prepare_tools(entries, cache_dir, overrides, offline=offline) if prepare else
              discover_tools(entries, cache_dir, overrides))
    for name in configured.keys() - explicit.keys():
        if name in result:
            field = f"tools.{name}.path"
            source = f"{project.tools.sources[field]}: {field}"
            row = result[name]
            if row["source"] == "explicit":
                row["source"] = source
            row["diagnostics"] = [f"{source}: {message}" for message in row["diagnostics"]]
    return result


def find_tool(project, name, entries=None):
    if project.tools.select(f"tools.{name}.path") is not None:
        if not entries or name not in entries:
            manifest = read_manifest(DEFAULT_MANIFEST)
            entries = manifest["tools"] | manifest["quality_tools"] | manifest["optional_tools"]
            if name in {"clang-format", "clang-tidy"}:
                entries[name] = {"version": manifest["clang_version"]}
        result = project_tools(project, {name: entries[name]}, project.root / "build/tools")[name]
        if result["path"]:
            return result["path"]
        raise SetupError("\n".join(result["diagnostics"]))
    if entries and name in entries:
        result = resolve_tool(name, entries[name], project.root / "build/tools")
        if result["path"]:
            return result["path"]
        raise SetupError("\n".join(result["diagnostics"]))
    executable = shutil.which(name)
    if executable:
        return executable
    raise SetupError(f"Tool {name!r} is unavailable. Select or prepare it for this workspace.")


def native_call(arguments, workspace, environment=None):
    return subprocess.run(arguments, cwd=workspace, env=environment, check=False).returncode
