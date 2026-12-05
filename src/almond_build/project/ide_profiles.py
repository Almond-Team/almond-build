"""Resolve the configurations and target identities of an IDE solution."""

import os
from argparse import Namespace
from dataclasses import dataclass

from almond_build.integrations.configuration import discover_profile_environment
from almond_build.integrations.tools import DEFAULT_MANIFEST, bazel_command, discover_tools, read_manifest
from almond_build.integrations.windows import SetupError
from almond_build.project.managed_model import resolve_model


@dataclass
class IdeProfile:
    name: str
    targets: dict[str, str]
    runnable: set[str]
    unavailable: str | None = None
    default: bool = False
    display_name: str | None = None

    @property
    def base_label(self):
        return self.display_name or self.fallback_label

    @property
    def fallback_label(self):
        prefix = "Default" if self.default else "Profile"
        return f"{prefix} - {self.name}"

    def mark_availability(self, label):
        return f"{label} (unavailable)" if self.unavailable else label

    @property
    def label(self):
        return self.mark_availability(self.base_label)

    @property
    def project_configuration(self):
        return self.mark_availability(self.fallback_label)


def profile_matrix(project):
    profiles = []
    names = [project.default_profile, *(name for name in project.profiles if name != project.default_profile)]
    if len({name.casefold() for name in names}) != len(names):
        raise SetupError("IDE configuration names must be distinct ignoring case.")
    for name in names:
        targets, runnable = {}, set()
        platform, arch = "windows", "x86_64"
        if project.manifest:
            selection = resolve_model(project.manifest, name, project.backend)
            platform, arch = (selection["configuration"][key] for key in ("platform", "arch"))
            for key, target in selection["targets"].items():
                targets[key] = (f"//{target['bazel_package']}:{target['name']}" if project.backend == "bazel"
                                else target["name"])
                if target["kind"] in {"executable", "test"}:
                    runnable.add(key)
        reason = None
        if (platform, arch) != ("windows", "x86_64"):
            reason = f"No IDE toolchain for {platform}/{arch}."
        elif os.name != "nt":
            reason = "The Windows x64 IDE toolchain is unavailable on this host."
        profiles.append(IdeProfile(name, targets, runnable, reason, default=name == project.default_profile,
                                   display_name=project.ide_names.get(name)))
    return profiles


def check_labels(profiles):
    for attribute in ("base_label", "label"):
        labels = {}
        for profile in profiles:
            label = getattr(profile, attribute)
            if previous := labels.get(label.casefold()):
                raise SetupError(f"IDE configuration {label!r} is shared by profiles {previous!r} and {profile.name!r}.")
            labels[label.casefold()] = profile.name


def check_toolchain(project, profiles, *, offline):
    candidates = [profile for profile in profiles if not profile.unavailable]
    if not candidates:
        return
    manifest = read_manifest(DEFAULT_MANIFEST)
    for field in ("msvc_toolset", "sdk_version", "clang_version"):
        if not manifest.get(field):
            raise SetupError(f"Tool manifest must specify {field}.")
    try:
        discover_profile_environment(Namespace(vs_root=None, msvc_toolset=None, clang_cl=None,
                                               sdk_root=None, sdk_version=None), manifest)
        if offline:
            cache = project.root / "build/tools"
            names = ("xmake",) if project.backend == "xmake" else ("bazelisk", "bazel")
            tools = discover_tools({name: manifest["tools"][name] for name in names}, cache, {})
            available = (tools["xmake"]["path"] if project.backend == "xmake" else
                         bazel_command(tools, cache, manifest["tools"]["bazel"]))
            if not available:
                reasons = [message for tool in tools.values() for message in tool["diagnostics"]]
                raise SetupError(f"{project.backend} is unavailable offline. " + " ".join(reasons))
    except SetupError as error:
        for profile in candidates:
            profile.unavailable = str(error)


def selected_targets(profiles, requested):
    targets = dict.fromkeys(key for profile in profiles for key in profile.targets)
    if not requested:
        return tuple(targets)
    unknown = dict.fromkeys(key for key in requested if key not in targets)
    if unknown:
        raise SetupError(f"IDE target is unknown or inactive for the selected backend: {', '.join(unknown)}")
    return tuple(dict.fromkeys(requested))
