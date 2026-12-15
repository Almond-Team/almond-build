use super::{Export, ItemKind, Projection, Result, identifier, path_text, relative};
use crate::process::{Cancellation, CommandSpec};
use crate::storage::workspace_directory;
use quick_xml::{
    Writer,
    events::{BytesEnd, BytesStart, BytesText, Event},
};
use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write as _;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

const MSBUILD: &str = "http://schemas.microsoft.com/developer/msbuild/2003";
const CPP_IMPORTS: [&str; 3] = [
    "Microsoft.Cpp.Default.props",
    "Microsoft.Cpp.props",
    "Microsoft.Cpp.targets",
];

pub(super) struct VcTargets {
    pub directory: PathBuf,
    pub fingerprint: blake3::Hash,
}

impl VcTargets {
    pub fn verify_unchanged(&self) -> Result<()> {
        if self.fingerprint != fingerprint(&self.directory)? {
            return Err(format!(
                "the C++ imports in {} changed during IDE export. Retry the operation",
                self.directory.display()
            )
            .into());
        }
        Ok(())
    }
}

pub(super) fn probe_vc_targets(
    root: &Path,
    executable: &Path,
    cancellation: &Cancellation,
) -> Result<VcTargets> {
    let logs = workspace_directory(root, Path::new("build/almond/logs"))?;
    let scratch = tempfile::Builder::new()
        .prefix("msbuild-vc-targets-")
        .tempdir_in(&logs)?;
    let probe = scratch.path().join("inspect.proj");
    fs::write(&probe, format!(r#"<Project xmlns="{MSBUILD}" />"#))?;
    let spec = CommandSpec {
        executable: executable.to_owned(),
        args: [
            probe.into_os_string(),
            "-nologo".into(),
            "-noAutoResponse".into(),
            "-nodeReuse:false".into(),
            // MSBuild emits JSON when asked for multiple properties, including escaped Unicode.
            "-getProperty:VCTargetsPath,MSBuildProjectFullPath".into(),
        ]
        .into(),
        directory: root.to_owned(),
        environment: BTreeMap::from([("VCTargetsPath".into(), None)]),
        timeout: Duration::from_secs(30),
    };
    let report = spec
        .run(&logs, "msbuild-vc-targets-", cancellation)?
        .require_success(executable)?;
    let bytes = fs::read(&report.stdout)?;
    let values: serde_json::Value = serde_json::from_slice(
        bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&bytes),
    )
    .map_err(|error| {
        format!(
            "cannot read VCTargetsPath from {}: {error}",
            report.stdout.display()
        )
    })?;
    let path = Path::new(
        values["Properties"]["VCTargetsPath"]
            .as_str()
            .unwrap_or_default(),
    );
    if !path.is_absolute() {
        return Err(format!(
            "MSBuild returned no absolute VCTargetsPath ({path:?}). See {}",
            report.stdout.display()
        )
        .into());
    }
    let directory = dunce::canonicalize(path)
        .map_err(|error| format!("cannot resolve VCTargetsPath {}: {error}", path.display()))?;
    let fingerprint = fingerprint(&directory)?;
    Ok(VcTargets {
        directory,
        fingerprint,
    })
}

fn fingerprint(directory: &Path) -> Result<blake3::Hash> {
    let mut hash = blake3::Hasher::new();
    hash.update(directory.as_os_str().as_encoded_bytes());
    for name in CPP_IMPORTS {
        let file = directory.join(name);
        let contents = fs::read(&file).map_err(|error| {
            format!(
                "cannot read required C++ import {}: {error}",
                file.display()
            )
        })?;
        hash.update(blake3::hash(&contents).as_bytes());
    }
    Ok(hash.finalize())
}

pub fn project(export: &Export<'_>, project: &Projection<'_>) -> Result<Vec<u8>> {
    let mut xml = Xml::new();
    xml.start(
        "Project",
        &[("DefaultTargets", "Build"), ("xmlns", MSBUILD)],
    )?;
    xml.start("ItemGroup", &[("Label", "ProjectConfigurations")])?;
    for profile in project.settings.keys() {
        xml.start(
            "ProjectConfiguration",
            &[("Include", &format!("{profile}|x64"))],
        )?;
        xml.text("Configuration", profile)?;
        xml.text("Platform", "x64")?;
        xml.end("ProjectConfiguration")?;
    }
    xml.end("ItemGroup")?;
    xml.start("PropertyGroup", &[("Label", "Globals")])?;
    xml.text("ProjectGuid", &format!("{{{}}}", project.guid))?;
    xml.text("Keyword", "MakeFileProj")?;
    xml.text("RootNamespace", &project.name)?;
    let windows = crate::toolchain::windows()?;
    xml.text("WindowsTargetPlatformVersion", &windows.sdk_version)?;
    xml.text("VCToolsVersion", &windows.msvc_toolset)?;
    if let Some(path) = export.vc_targets_path {
        write_vc_targets(&mut xml, path)?;
    }
    xml.end("PropertyGroup")?;
    import(&mut xml, "Microsoft.Cpp.Default.props")?;
    for profile in project.settings.keys() {
        let condition = condition(profile);
        xml.start(
            "PropertyGroup",
            &[("Condition", &condition), ("Label", "Configuration")],
        )?;
        xml.text("ConfigurationType", "Makefile")?;
        xml.end("PropertyGroup")?;
    }
    import(&mut xml, "Microsoft.Cpp.props")?;
    xml.empty("ImportGroup", &[("Label", "ExtensionSettings")])?;
    xml.start("ImportGroup", &[("Label", "PropertySheets")])?;
    xml.empty(
        "Import",
        &[
            ("Project", &fragment_name(project, "props")?),
            ("Label", "Almond"),
        ],
    )?;
    let user_props = "$(UserRootDir)\\Microsoft.Cpp.$(Platform).user.props";
    xml.empty(
        "Import",
        &[
            ("Project", user_props),
            (
                "Condition",
                "exists('$(UserRootDir)\\Microsoft.Cpp.$(Platform).user.props')",
            ),
            ("Label", "LocalAppDataPlatform"),
        ],
    )?;
    xml.end("ImportGroup")?;
    xml.empty("PropertyGroup", &[("Label", "UserMacros")])?;
    write_items(export, project, &mut xml, false)?;
    import(&mut xml, "Microsoft.Cpp.targets")?;
    xml.start("ImportGroup", &[("Label", "ExtensionTargets")])?;
    xml.empty(
        "Import",
        &[("Project", &fragment_name(project, "targets")?)],
    )?;
    xml.end("ImportGroup")?;
    xml.end("Project")?;
    Ok(xml.finish())
}

fn write_vc_targets(xml: &mut Xml, directory: &Path) -> Result<()> {
    let mut condition = "'$(VCTargetsPath)' == ''".to_owned();
    for name in CPP_IMPORTS {
        write!(condition, " Or !Exists('$(VCTargetsPath)\\{name}')")?;
    }
    let mut literal = String::new();
    for ch in path_text(directory)?.trim_end_matches(['\\', '/']).chars() {
        if matches!(ch, '%' | '$' | '@' | '\'' | '(' | ')' | ';' | '?' | '*') {
            write!(literal, "%{:02X}", ch as u32)?;
        } else {
            literal.push(ch);
        }
    }
    literal.push('\\');
    xml.start("VCTargetsPath", &[("Condition", &condition)])?;
    xml.0.write_event(Event::Text(BytesText::new(&literal)))?;
    xml.end("VCTargetsPath")
}

pub fn properties(export: &Export<'_>, project: &Projection<'_>) -> Result<Vec<u8>> {
    let mut xml = Xml::new();
    xml.start("Project", &[("xmlns", MSBUILD)])?;
    xml.start("PropertyGroup", &[("Label", "AlmondTools")])?;
    xml.text("AlmondExecutablePath", path_text(&export.executable)?)?;
    xml.end("PropertyGroup")?;
    let mut environment = String::new();
    for (name, path) in &export.tools {
        environment.push_str(&format!(
            "set {} && ",
            quote(&format!("{name}={}", path_text(path)?))?
        ));
    }
    let mut command = format!(
        "{environment}{} --format human --workspace {}",
        quote("$(AlmondExecutablePath)")?,
        quote(path_text(export.root)?)?
    );
    for (flag, path) in export.cli_tools.arguments() {
        command.push_str(&format!(" {flag} {}", quote(path_text(path)?)?));
    }
    for (profile, settings) in &project.settings {
        xml.start("PropertyGroup", &[("Condition", &condition(profile))])?;
        let backend = match export.backend {
            crate::model::Backend::Xmake => "xmake",
            crate::model::Backend::Bazel => "bazel",
        };
        let mut arguments = format!(
            "--backend {backend} --profile {profile} --target {}{}",
            quote(&project.name)?,
            if export.offline { " --offline" } else { "" }
        );
        for option in export.options {
            arguments.push_str(" --option ");
            arguments.push_str(&quote(option)?);
        }
        for (property, operation) in [
            ("NMakeBuildCommandLine", "project"),
            ("NMakeReBuildCommandLine", "rebuild"),
            ("NMakeCleanCommandLine", "clean"),
        ] {
            let line = match &project.refresh_request {
                Some(_) if operation == "clean" => "exit /b 0".to_owned(),
                Some(request) => format!(
                    "{command} ide refresh --request {request} && echo Almond refreshed the solution files. If the project tree still shows old files, reopen the solution."
                ),
                None => {
                    let policy = if operation == "clean" {
                        ""
                    } else if export.build_missing {
                        " --build-missing"
                    } else {
                        " --no-build-missing"
                    };
                    format!("{command} build {operation} --ide-diagnostics {arguments}{policy}")
                }
            };
            xml.text(property, &line)?;
        }
        if let Some(artifact) = project.artifacts.get(profile) {
            xml.text("NMakeOutput", path_text(&artifact.output)?)?;
            if project.extension() == Some("exe") {
                xml.text("LocalDebuggerCommand", path_text(&artifact.output)?)?;
                let launch = export.launch.filter(|launch| launch.target == project.name);
                let directory = launch
                    .and_then(|launch| launch.directory.as_deref())
                    .map(|directory| export.root.join(directory));
                xml.text(
                    "LocalDebuggerWorkingDirectory",
                    path_text(directory.as_deref().unwrap_or(&artifact.rundir))?,
                )?;
                if let Some(launch) = launch {
                    let arguments = launch
                        .arguments
                        .iter()
                        .map(|value| argv(value))
                        .collect::<Vec<_>>()
                        .join(" ");
                    xml.text("LocalDebuggerCommandArguments", &arguments)?;
                }
                let environment = debugger_environment(
                    artifact,
                    &export.runtime_directories[profile],
                    launch,
                    "PATH",
                    "$(Path)",
                )?
                .into_values()
                .map(|(name, value)| format!("{name}={value}"))
                .collect::<Vec<_>>();
                xml.text("LocalDebuggerEnvironment", &environment.join("\n"))?;
                xml.text("LocalDebuggerMergeEnvironment", "true")?;
                xml.text("DebuggerFlavor", "WindowsLocalDebugger")?;
            }
        }
        if !settings.includes.is_empty() {
            xml.text(
                "NMakeIncludeSearchPath",
                &settings
                    .includes
                    .iter()
                    .map(String::as_str)
                    .collect::<Vec<_>>()
                    .join(";"),
            )?;
        }
        if !settings.defines.is_empty() {
            xml.text(
                "NMakePreprocessorDefinitions",
                &settings
                    .defines
                    .iter()
                    .map(String::as_str)
                    .collect::<Vec<_>>()
                    .join(";"),
            )?;
        }
        let standard = export.cpp_standards[profile];
        if project.refresh_request.is_none() {
            let switch = if standard == 23 {
                "/std:c++latest".to_owned()
            } else {
                format!("/std:c++{standard}")
            };
            xml.text("NMakeAdditionalOptions", &switch)?;
        }
        xml.end("PropertyGroup")?;
        if project.refresh_request.is_none() {
            let condition = condition(profile);
            xml.start("ItemDefinitionGroup", &[("Condition", &condition)])?;
            xml.start("ClCompile", &[])?;
            xml.text("LanguageStandard", &format!("stdcpp{standard}"))?;
            xml.end("ClCompile")?;
            xml.end("ItemDefinitionGroup")?;
        }
    }
    xml.end("Project")?;
    Ok(xml.finish())
}

pub(super) fn debugger_environment(
    artifact: &super::Artifact,
    library_paths: &[PathBuf],
    launch: Option<&crate::model::Launch>,
    path_key: &str,
    parent_path: &str,
) -> Result<BTreeMap<String, (String, String)>> {
    let mut environment: BTreeMap<_, _> = artifact
        .environment
        .iter()
        .chain(launch.into_iter().flat_map(|launch| &launch.environment))
        .map(|(name, value)| (name.to_ascii_uppercase(), (name.clone(), value.clone())))
        .collect();
    let configured_path = environment.remove("PATH");
    let inherited = configured_path
        .as_ref()
        .map_or(parent_path, |(_, value)| value);
    let mut seen = BTreeSet::new();
    let runtime = artifact
        .output
        .parent()
        .into_iter()
        .chain(library_paths.iter().map(PathBuf::as_path))
        .map(Path::to_owned)
        .chain(std::env::split_paths(inherited))
        .filter(|directory| seen.insert(directory.clone()));
    let path = std::env::join_paths(runtime)?
        .into_string()
        .map_err(|_| "debugger PATH cannot be represented as UTF-8")?;
    environment.insert("PATH".into(), (path_key.into(), path));
    Ok(environment)
}

pub fn targets() -> Result<Vec<u8>> {
    let mut xml = Xml::new();
    xml.start("Project", &[("xmlns", MSBUILD)])?;
    xml.start(
        "Target",
        &[
            ("Name", "AlmondRequireExecutable"),
            ("BeforeTargets", "Build;Rebuild;Clean"),
            ("Condition", "'$(DesignTimeBuild)' != 'true'"),
        ],
    )?;
    xml.empty("Error", &[
        ("Condition", "!Exists('$(AlmondExecutablePath)')"),
        ("Code", "ALMOND1001"),
        ("Text", "Almond CLI was not found at $(AlmondExecutablePath). Regenerate the solution with the installed CLI."),
    ])?;
    xml.end("Target")?;
    xml.end("Project")?;
    Ok(xml.finish())
}

fn fragment_name(project: &Projection<'_>, suffix: &str) -> Result<String> {
    Ok(format!(
        "{}.almond.{suffix}",
        path_text(Path::new(
            project.path.file_name().ok_or("missing project filename")?
        ))?
    ))
}

pub fn filters(export: &Export<'_>, project: &Projection<'_>) -> Result<Vec<u8>> {
    let mut xml = Xml::new();
    xml.start("Project", &[("ToolsVersion", "4.0"), ("xmlns", MSBUILD)])?;
    if !project.filters.is_empty() {
        xml.start("ItemGroup", &[])?;
        for path in &project.filters {
            let text = path_text(path)?.replace('/', "\\");
            xml.start("Filter", &[("Include", &text)])?;
            xml.text(
                "UniqueIdentifier",
                &format!("{{{}}}", identifier(&[export.name, &project.name, &text])),
            )?;
            xml.end("Filter")?;
        }
        xml.end("ItemGroup")?;
    }
    write_items(export, project, &mut xml, true)?;
    xml.end("Project")?;
    Ok(xml.finish())
}

fn write_items(
    export: &Export<'_>,
    project: &Projection<'_>,
    xml: &mut Xml,
    filters: bool,
) -> Result<()> {
    if project.files.is_empty() {
        return Ok(());
    }
    xml.start("ItemGroup", &[])?;
    let project_directory = project.path.parent().ok_or("no project directory")?;
    for (path, kind) in &project.files {
        let absolute = export.root.join(path);
        let include = relative(&absolute, project_directory)
            .or_else(|_| path_text(&absolute).map(str::to_owned))?;
        let tag = match kind {
            ItemKind::Source => "ClCompile",
            ItemKind::Header => "ClInclude",
            ItemKind::Resource => "ResourceCompile",
            ItemKind::Natvis => "Natvis",
            ItemKind::Other => "None",
        };
        let parent = path
            .parent()
            .filter(|path| !path.as_os_str().is_empty() && path.is_relative());
        if let Some(filter) = parent.filter(|_| filters) {
            xml.start(tag, &[("Include", &include)])?;
            xml.text("Filter", &path_text(filter)?.replace('/', "\\"))?;
            xml.end(tag)?;
        } else {
            xml.empty(tag, &[("Include", &include)])?;
        }
    }
    xml.end("ItemGroup")?;
    Ok(())
}

fn condition(profile: &str) -> String {
    format!("'$(Configuration)|$(Platform)'=='{profile}|x64'")
}

fn import(xml: &mut Xml, file: &str) -> Result<()> {
    xml.empty(
        "Import",
        &[("Project", &format!("$(VCTargetsPath)\\{file}"))],
    )
}

fn quote(value: &str) -> Result<String> {
    if value.contains(['"', '%', '!', '\r', '\n']) {
        return Err(format!("MSBuild command cannot quote this path: {value}").into());
    }
    Ok(format!("\"{value}\""))
}

pub(super) fn argv(value: &str) -> String {
    let mut result = String::from("\"");
    let mut slashes = 0;
    for ch in value.chars() {
        if ch == '\\' {
            slashes += 1;
            continue;
        }
        if ch == '"' {
            result.extend(std::iter::repeat_n('\\', slashes * 2 + 1));
        } else {
            result.extend(std::iter::repeat_n('\\', slashes));
        }
        result.push(ch);
        slashes = 0;
    }
    result.extend(std::iter::repeat_n('\\', slashes * 2));
    result.push('"');
    result
}

pub(super) struct Xml(Writer<Vec<u8>>);

impl Xml {
    pub fn new() -> Self {
        Self(Writer::new_with_indent(Vec::new(), b' ', 2))
    }

    pub fn start(&mut self, name: &str, attributes: &[(&str, &str)]) -> Result<()> {
        let mut tag = BytesStart::new(name);
        tag.extend_attributes(attributes.iter().copied());
        self.0.write_event(Event::Start(tag))?;
        Ok(())
    }

    pub fn empty(&mut self, name: &str, attributes: &[(&str, &str)]) -> Result<()> {
        let mut tag = BytesStart::new(name);
        tag.extend_attributes(attributes.iter().copied());
        self.0.write_event(Event::Empty(tag))?;
        Ok(())
    }

    pub fn text(&mut self, name: &str, contents: &str) -> Result<()> {
        self.start(name, &[])?;
        self.0.write_event(Event::Text(BytesText::new(contents)))?;
        self.end(name)
    }

    pub fn end(&mut self, name: &str) -> Result<()> {
        self.0.write_event(Event::End(BytesEnd::new(name)))?;
        Ok(())
    }

    pub fn finish(self) -> Vec<u8> {
        let mut contents = self.0.into_inner();
        contents.push(b'\n');
        contents
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn vc_targets_path_escapes_msbuild_and_xml() -> Result<()> {
        let mut xml = Xml::new();
        write_vc_targets(&mut xml, Path::new(r"C:\VS & 日本\Bob's $(path); @x%25\"))?;
        let text = String::from_utf8(xml.finish())?;
        assert!(text.contains(r"C:\VS &amp; 日本\Bob%27s %24%28path%29%3B %40x%2525\"));
        for name in CPP_IMPORTS {
            assert!(text.contains(&format!(r"$(VCTargetsPath)\{name}")));
        }
        Ok(())
    }
}
