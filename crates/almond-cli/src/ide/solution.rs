use super::msbuild::Xml;
use super::{Export, Projection, Result, identifier, relative};
use std::collections::BTreeMap;
use std::fmt::Write;

const CPP: &str = "{8BC9CEB8-8B4A-11D0-8D11-00A0C91BC942}";
const FOLDER: &str = "{2150E333-8FDC-42A3-9474-1A3956D46DE8}";

pub fn sln(export: &Export<'_>) -> Result<String> {
    let groups = groups(export);
    let mut output = String::from(
        "Microsoft Visual Studio Solution File, Format Version 12.00\n# Visual Studio Version 17\n",
    );
    output.push_str(
        "VisualStudioVersion = 17.0.31903.59\nMinimumVisualStudioVersion = 10.0.40219.1\n",
    );
    for project in &export.projects {
        let path = relative(&project.path, &export.directory)?;
        reject_sln_controls(&path)?;
        writeln!(
            output,
            "Project(\"{CPP}\") = \"{}\", \"{path}\", \"{{{}}}\"",
            project.name, project.guid
        )?;
        if !project.dependencies.is_empty() {
            output.push_str("\tProjectSection(ProjectDependencies) = postProject\n");
            for name in &project.dependencies {
                let dependency = export
                    .projects
                    .iter()
                    .find(|row| row.name == *name)
                    .ok_or("target dependency not exported")?;
                writeln!(output, "\t\t{{{0}}} = {{{0}}}", dependency.guid)?;
            }
            output.push_str("\tEndProjectSection\n");
        }
        output.push_str("EndProject\n");
    }
    for (name, guid) in &groups {
        let label = name
            .rsplit('/')
            .next()
            .ok_or("solution folder name missing")?;
        reject_sln_controls(label)?;
        writeln!(
            output,
            "Project(\"{FOLDER}\") = \"{label}\", \"{label}\", \"{{{guid}}}\"\nEndProject"
        )?;
    }
    if !export.items.is_empty() {
        let guid = identifier(&[export.name, "Solution Items"]);
        writeln!(
            output,
            "Project(\"{FOLDER}\") = \"Solution Items\", \"Solution Items\", \"{{{guid}}}\""
        )?;
        output.push_str("\tProjectSection(SolutionItems) = preProject\n");
        for item in &export.items {
            let path = relative(item, &export.directory)?;
            reject_sln_controls(&path)?;
            writeln!(output, "\t\t{path} = {path}")?;
        }
        output.push_str("\tEndProjectSection\nEndProject\n");
    }
    output.push_str("Global\n\tGlobalSection(SolutionConfigurationPlatforms) = preSolution\n");
    for profile in &export.profiles {
        let label = export.profile_labels[profile];
        writeln!(output, "\t\t{label}|x64 = {label}|x64")?;
    }
    output.push_str(
        "\tEndGlobalSection\n\tGlobalSection(ProjectConfigurationPlatforms) = postSolution\n",
    );
    for project in &export.projects {
        for profile in &export.profiles {
            let (selected, available) = project.project_profile(profile)?;
            let label = export.profile_labels[profile];
            writeln!(
                output,
                "\t\t{{{}}}.{label}|x64.ActiveCfg = {selected}|x64",
                project.guid
            )?;
            if available && project.participates() {
                writeln!(
                    output,
                    "\t\t{{{}}}.{label}|x64.Build.0 = {selected}|x64",
                    project.guid
                )?;
            }
        }
    }
    output.push_str("\tEndGlobalSection\n");
    if !groups.is_empty() {
        output.push_str("\tGlobalSection(NestedProjects) = preSolution\n");
        for (name, guid) in &groups {
            if let Some((parent, _)) = name.rsplit_once('/') {
                writeln!(output, "\t\t{{{guid}}} = {{{}}}", groups[parent])?;
            }
        }
        for project in &export.projects {
            if let Some(group) = &project.group {
                writeln!(
                    output,
                    "\t\t{{{}}} = {{{}}}",
                    project.guid,
                    groups[group.as_str()]
                )?;
            }
        }
        output.push_str("\tEndGlobalSection\n");
    }
    output.push_str("EndGlobal\n");
    Ok(output.replace('\n', "\r\n"))
}

pub fn slnx(export: &Export<'_>) -> Result<Vec<u8>> {
    let mut xml = Xml::new();
    xml.start("Solution", &[])?;
    xml.start("Configurations", &[])?;
    for profile in &export.profiles {
        xml.empty("BuildType", &[("Name", export.profile_labels[profile])])?;
    }
    xml.empty("Platform", &[("Name", "x64")])?;
    xml.end("Configurations")?;
    for project in export
        .projects
        .iter()
        .filter(|project| project.group.is_none())
    {
        xml_project(&mut xml, export, project)?;
    }
    for (name, guid) in groups(export) {
        let folder = format!("/{name}/");
        xml.start("Folder", &[("Name", &folder), ("Id", &guid)])?;
        for project in export
            .projects
            .iter()
            .filter(|project| project.group.as_deref() == Some(name))
        {
            xml_project(&mut xml, export, project)?;
        }
        xml.end("Folder")?;
    }
    if !export.items.is_empty() {
        xml.start(
            "Folder",
            &[
                ("Name", "/Solution Items/"),
                ("Id", &identifier(&[export.name, "Solution Items"])),
            ],
        )?;
        for item in &export.items {
            let path = relative(item, &export.directory)?.replace('\\', "/");
            xml.empty("File", &[("Path", &path)])?;
        }
        xml.end("Folder")?;
    }
    xml.end("Solution")?;
    Ok(xml.finish())
}

fn xml_project(xml: &mut Xml, export: &Export<'_>, project: &Projection<'_>) -> Result<()> {
    let path = relative(&project.path, &export.directory)?.replace('\\', "/");
    let attributes = [
        ("Path", path.as_str()),
        ("Id", project.guid.as_str()),
        ("DisplayName", project.name.as_str()),
    ];
    if project.dependencies.is_empty()
        && project.participates()
        && project.external.is_none()
        && project.settings.len() == export.profiles.len()
        && export
            .profile_labels
            .iter()
            .all(|(logical, label)| logical == label)
    {
        xml.empty("Project", &attributes)?;
    } else {
        xml.start("Project", &attributes)?;
        if !project.participates() {
            xml.empty("Build", &[("Project", "false")])?;
        }
        for &profile in &export.profiles {
            let (selected, available) = project.project_profile(profile)?;
            let label = export.profile_labels[profile];
            let condition = format!("{label}|x64");
            if selected != label {
                xml.empty(
                    "BuildType",
                    &[("Solution", &condition), ("Project", selected)],
                )?;
            }
            if !available && project.participates() {
                xml.empty("Build", &[("Solution", &condition), ("Project", "false")])?;
            }
        }
        for name in &project.dependencies {
            let dependency = export
                .projects
                .iter()
                .find(|row| row.name == *name)
                .ok_or("target dependency not exported")?;
            let path = relative(&dependency.path, &export.directory)?.replace('\\', "/");
            xml.empty("BuildDependency", &[("Project", &path)])?;
        }
        xml.end("Project")?;
    }
    Ok(())
}

fn groups<'a>(export: &'a Export<'_>) -> BTreeMap<&'a str, String> {
    let mut groups = BTreeMap::new();
    for project in &export.projects {
        let mut group = project.group.as_deref();
        while let Some(path) = group {
            groups
                .entry(path)
                .or_insert_with(|| identifier(&[export.name, "folder", path]));
            group = path.rsplit_once('/').map(|(parent, _)| parent);
        }
    }
    groups
}

fn reject_sln_controls(path: &str) -> Result<()> {
    if path.contains(['"', '\r', '\n', '\t']) || path.contains(" = ") {
        return Err(format!("path cannot be represented in a .sln file: {path:?}").into());
    }
    Ok(())
}
