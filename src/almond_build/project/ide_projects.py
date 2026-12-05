"""Combine prepared native IDE projects into solution configurations."""

import copy
import os
import xml.etree.ElementTree as xml
from dataclasses import dataclass
from pathlib import Path

from almond_build.integrations.configuration import workspace_write_lock, write_text
from almond_build.integrations.windows import SetupError
from almond_build.project.solutions import MSBUILD_NS, VC_PROJECT_TYPE, check_solution_export, export_marker


def tag(name):
    return f"{{{MSBUILD_NS}}}{name}"


def condition(profile):
    return f"'$(Configuration)|$(Platform)'=='{profile.project_configuration}|x64'"


def constrain(element, predicate):
    previous = element.get("Condition")
    element.set("Condition", f"({previous}) And ({predicate})" if previous else predicate)


def merge_file_items(items, group, old_config, profile, source_dirs):
    file_tags = {tag(name) for name in ("ClCompile", "ClInclude", "None", "ResourceCompile", "CustomBuild", "Natvis")}
    for source in list(group):
        include = source.get("Include")
        if source.tag not in file_tags or not include:
            continue
        group.remove(source)
        for macro, path in source_dirs.items():
            include = include.replace(macro, path)
        key = source.tag, os.path.normcase(os.path.normpath(include))
        item, active = items.setdefault(key, (xml.Element(source.tag, Include=include), []))
        predicate = condition(profile)
        for parent in (group, source):
            if parent.get("Condition"):
                expression = parent.get("Condition").replace(old_config, f"{profile.project_configuration}|x64")
                predicate = f"({predicate}) And ({expression})"
        active.append(predicate)
        for metadata in source:
            if metadata.get("Condition"):
                metadata.set("Condition", metadata.get("Condition").replace(old_config, f"{profile.project_configuration}|x64"))
            constrain(metadata, predicate)
            item.append(metadata)


@dataclass(frozen=True)
class Fragment:
    path: Path
    guid: str
    project: xml.Element


def project_entries(solution):
    result = {}
    for line in solution.read_text(encoding="utf-8-sig").splitlines():
        if not line.startswith(f'Project("{VC_PROJECT_TYPE}")'):
            continue
        _, name, filename, guid = line.split('"')[1::2]
        path = solution.parent / filename
        result[name] = (path, guid)
    return result


def read_projects(solution):
    return {name: Fragment(path, guid, xml.parse(path).getroot())
            for name, (path, guid) in project_entries(solution).items()}


def properties(parent, values):
    group = xml.SubElement(parent, tag("PropertyGroup"))
    for name, value in values.items():
        xml.SubElement(group, tag(name)).text = str(value)
    return group


def configuration_groups(fragment, profile, launcher, items):
    old = fragment.project.find(f"{tag('ItemGroup')}[@Label='ProjectConfigurations']/{tag('ProjectConfiguration')}")
    if old is None:
        raise SetupError(f"Missing project configuration in {fragment.path}.")
    old_config = old.get("Include")
    groups = [[]]
    imports = []
    source_dirs = {}
    for original in fragment.project:
        element = copy.deepcopy(original)
        if element.tag == tag("ItemGroup") and element.get("Label") == "ProjectConfigurations":
            continue
        if element.tag == tag("Import"):
            imports.append(element)
            groups.append([])
            continue
        if element.get("Label") == "Globals":
            for child in list(element):
                if child.tag in {tag("ProjectGuid"), tag("Configuration"), tag("Platform")}:
                    element.remove(child)
                elif child.tag in {tag("XmakeProjectDir"), tag("XmakeScriptDir")} and child.text:
                    child.text = str((fragment.path.parent / child.text).resolve())
                    source_dirs[f"$({child.tag.rsplit('}', 1)[-1]})"] = child.text
            element.attrib.pop("Label")
        if element.get("Label") == "XmakeProgram":
            element.find(tag("XmakeProgramFile")).text = str(launcher)
        if element.tag == tag("ItemGroup"):
            merge_file_items(items, element, old_config, profile, source_dirs)
            if not len(element):
                continue
        previous = element.get("Condition")
        if previous:
            element.set("Condition", previous.replace(old_config, f"{profile.project_configuration}|x64"))
        else:
            constrain(element, condition(profile))
        groups[-1].append(element)
    return groups, imports


def project_xml(guid, profiles, key, fragments, launchers):
    project = xml.Element(tag("Project"), DefaultTargets="Build", InitialTargets="AlmondCheckConfiguration")
    configurations = xml.SubElement(project, tag("ItemGroup"), Label="ProjectConfigurations")
    for profile in profiles:
        name = profile.project_configuration
        node = xml.SubElement(configurations, tag("ProjectConfiguration"), Include=f"{name}|x64")
        xml.SubElement(node, tag("Configuration")).text = name
        xml.SubElement(node, tag("Platform")).text = "x64"
    properties(project, {"ProjectGuid": guid}).set("Label", "Globals")
    defaults = properties(project, {"Configuration": profiles[0].project_configuration, "Platform": "x64"})
    for child in defaults:
        name = child.tag.rsplit("}", 1)[-1]
        child.set("Condition", f"'$({name})'==''")
    properties(project, {"AlmondUnavailable": "No IDE configuration for $(Configuration)|$(Platform)."})

    groups, imports = [], []
    items = {}
    for profile in profiles:
        fragment = fragments.get(profile.name, {}).get(profile.targets.get(key))
        if fragment is None:
            reason = profile.unavailable or f"Target {key} is inactive in profile {profile.name}."
            unavailable = properties(project, {"AlmondUnavailable": reason})
            unavailable.set("Condition", condition(profile))
            continue
        properties(project, {"AlmondUnavailable": ""}).set("Condition", condition(profile))
        source_groups, source_imports = configuration_groups(fragment, profile, launchers.get(profile.name), items)
        if not groups:
            groups, imports = source_groups, source_imports
        else:
            if [x.attrib for x in imports] != [x.attrib for x in source_imports]:
                raise SetupError(f"Inconsistent native project imports for {key} in {profile.name}.")
            for target, source in zip(groups, source_groups, strict=True):
                target.extend(source)

    # Keep file identities stable when the IDE switches its design-time configuration.
    # MSVC accepts configuration conditions on item metadata.
    for index, group in enumerate(groups):
        project.extend(group)
        if index == len(groups) - 2 and items:
            files = xml.SubElement(project, tag("ItemGroup"))
            for item, active in items.values():
                supported = " Or ".join(f"({predicate})" for predicate in active)
                xml.SubElement(item, tag("ExcludedFromBuild"), Condition=f"!({supported})").text = "true"
                files.append(item)
        if index < len(imports):
            constrain(imports[index], "'$(AlmondUnavailable)'==''")
            project.append(imports[index])
    inactive = "'$(AlmondUnavailable)'!=''"
    xml.SubElement(project, tag("Import"), Project=r"$(VCTargetsPath)\Microsoft.Cpp.Default.props", Condition=inactive)
    properties(project, {"ConfigurationType": "Makefile"}).set("Condition", inactive)
    for name in ("Microsoft.Cpp.props", "Microsoft.Cpp.targets"):
        xml.SubElement(project, tag("Import"), Project=rf"$(VCTargetsPath)\{name}", Condition=inactive)
    guard = xml.SubElement(project, tag("Target"), Name="AlmondCheckConfiguration",
                           Condition=f"{inactive} And '$(DesignTimeBuild)'!='true'")
    xml.SubElement(guard, tag("Error"), Text="$(AlmondUnavailable)")
    xml.register_namespace("", MSBUILD_NS)
    xml.indent(project)
    return xml.tostring(project, encoding="unicode", xml_declaration=True) + "\n"


def solution_text(destination, marker, profiles, projects):
    rows = ["Microsoft Visual Studio Solution File, Format Version 12.00", "# Visual Studio Version 18", marker]
    for title, (path, guid) in projects.items():
        relative = os.path.relpath(path, destination.parent)
        rows.extend([f'Project("{VC_PROJECT_TYPE}") = "{title}", "{relative}", "{guid}"', "EndProject"])
    rows += ["Global", "\tGlobalSection(SolutionConfigurationPlatforms) = preSolution"]
    for profile in profiles:
        label = f"{profile.label}|x64"
        rows.append(f"\t\t{label} = {label}")
    rows += ["\tEndGlobalSection", "\tGlobalSection(ProjectConfigurationPlatforms) = postSolution"]
    for key, (_, guid) in projects.items():
        for profile in profiles:
            label = f"{profile.label}|x64"
            configuration = f"{profile.project_configuration}|x64"
            rows.append(f"\t\t{guid}.{label}.ActiveCfg = {configuration}")
            if key in profile.targets and not profile.unavailable:
                rows.append(f"\t\t{guid}.{label}.Build.0 = {configuration}")
    return "\n".join([*rows, "\tEndGlobalSection", "EndGlobal", ""])


def publish(args, directory, files):
    with workspace_write_lock(directory, timeout=30):
        check_solution_export(args)
        marker = directory / "ownership.txt"
        previous = marker.read_text(encoding="utf-8").splitlines() if marker.is_file() else []
        if previous and previous[0] != export_marker(args):
            raise SetupError(f"Unexpected ownership marker: {marker}")
        for path in files:
            if path == args.solution_file:
                continue
            if not path.resolve().is_relative_to(directory.resolve()):
                raise SetupError(f"Invalid generated project path: {path}")
            if path.exists() and str(path.relative_to(directory)) not in previous[1:]:
                raise SetupError(f"A user file already exists at the generated project path: {path}")
        owner_list = {line for line in previous[1:]}
        owner_list.update(str(path.relative_to(directory)) for path in files if path.is_relative_to(directory))
        updates = {marker: "\n".join([export_marker(args), *sorted(owner_list), ""]), **files}
        backups = {path: path.read_bytes() if path.exists() else None for path in updates}
        written = []
        try:
            for path, content in updates.items():
                write_text(path, content)
                written.append(path)
        except OSError:
            for path in reversed(written):
                previous_content = backups[path]
                if previous_content is None:
                    path.unlink()
                else:
                    path.write_bytes(previous_content)
            raise
