use super::{Export, Result, msbuild, path_text, relative};
use std::collections::BTreeMap;
use std::path::PathBuf;

type Environment = Vec<(String, String)>;

pub(super) fn launches(
    export: &Export<'_>,
    launch_name: Option<&str>,
    solution_extension: &str,
    outputs: &mut BTreeMap<PathBuf, Vec<u8>>,
) -> Result<()> {
    for project in export
        .projects
        .iter()
        .filter(|row| row.extension() == Some("exe"))
    {
        let launch = export.launch.filter(|launch| launch.target == project.name);
        if launch.is_none()
            && project.artifacts.iter().all(|(profile, artifact)| {
                artifact.environment.is_empty() && export.runtime_directories[profile].is_empty()
            })
        {
            continue;
        }
        let mut environments = Vec::new();
        for (&profile, artifact) in &project.artifacts {
            let runtime = &export.runtime_directories[profile];
            let environment =
                msbuild::debugger_environment(artifact, runtime, launch, "Path", "$Path$")?;
            environments.push((
                export.profile_labels[profile],
                environment.into_values().collect(),
            ));
        }
        let path = relative(&project.path, &export.directory)?.replace('\\', "/");
        let name = match launch_name.filter(|_| launch.is_some()) {
            Some(launch) => format!("Almond {} - {launch}", project.name),
            None => format!("Almond {}", project.name),
        };
        let identity = crate::ide::identifier(&[export.name, &project.name]);
        let file = export.directory.join(".run").join(format!(
            "almond-{}.run.xml",
            identity.trim_matches(['{', '}'])
        ));
        outputs.insert(
            file,
            configuration(&name, &format!("$PROJECT_DIR$/{path}"), None, &environments)?,
        );
    }
    if let Some((project, request)) = export.projects.iter().find_map(|project| {
        project
            .refresh_request
            .as_deref()
            .map(|request| (project, request))
    }) {
        let path = relative(&project.path, &export.directory)?.replace('\\', "/");
        let directory = path_text(export.root)?;
        let arguments = format!(
            "--format human --workspace {} ide refresh --request {request}",
            msbuild::argv(directory),
        );
        let environment = export
            .tools
            .iter()
            .map(|(&name, path)| Ok((name.to_owned(), path_text(path)?.to_owned())))
            .collect::<Result<Environment>>()?;
        let environments: Vec<_> = export
            .profiles
            .iter()
            .map(|&profile| (export.profile_labels[profile], environment.clone()))
            .collect();
        outputs.insert(
            export
                .directory
                .join(".run")
                .join(format!("almond-refresh-{request}.run.xml")),
            configuration(
                &format!("Refresh Solution ({solution_extension})"),
                &format!("$PROJECT_DIR$/{path}"),
                Some(Command {
                    executable: path_text(&export.executable)?,
                    arguments: &arguments,
                    directory,
                }),
                &environments,
            )?,
        );
    }
    Ok(())
}

struct Command<'a> {
    executable: &'a str,
    arguments: &'a str,
    directory: &'a str,
}

fn configuration(
    name: &str,
    project: &str,
    command: Option<Command<'_>>,
    environments: &[(&str, Environment)],
) -> Result<Vec<u8>> {
    let build_first = command.is_none();
    let command = command.unwrap_or(Command {
        executable: "$(LocalDebuggerCommand)",
        arguments: "$(LocalDebuggerCommandArguments)",
        directory: "$(LocalDebuggerWorkingDirectory)",
    });
    let mut xml = msbuild::Xml::new();
    xml.start("component", &[("name", "ProjectRunConfigurationManager")])?;
    xml.start(
        "configuration",
        &[
            ("default", "false"),
            ("name", name),
            ("type", "CppProject"),
            ("factoryName", "C++ Project"),
        ],
    )?;
    for (index, (profile, environment)) in environments.iter().enumerate() {
        let element = format!("configuration_{}", index + 1);
        xml.start(&element, &[("setup", "1")])?;
        for (name, value) in [
            ("CONFIGURATION", *profile),
            ("PLATFORM", "x64"),
            ("CURRENT_LAUNCH_PROFILE", "Local"),
            ("EXE_PATH", command.executable),
            ("PROGRAM_PARAMETERS", command.arguments),
            ("WORKING_DIRECTORY", command.directory),
            ("PASS_PARENT_ENVS", "1"),
            ("USE_EXTERNAL_CONSOLE", "0"),
            ("TERMINAL_INTERACTION_BEHAVIOR", "AUTO_DETECT"),
            ("PROJECT_FILE_PATH", project),
        ] {
            xml.empty("option", &[("name", name), ("value", value)])?;
        }
        xml.start("envs", &[])?;
        for (name, value) in environment {
            xml.empty("env", &[("name", name), ("value", value)])?;
        }
        xml.end("envs")?;
        xml.end(&element)?;
    }
    for name in ["DEFAULT_PROJECT_PATH", "PROJECT_FILE_PATH"] {
        xml.empty("option", &[("name", name), ("value", project)])?;
    }
    xml.empty(
        "option",
        &[("name", "AUTO_SELECT_PRIORITY"), ("value", "0")],
    )?;
    xml.start("method", &[("v", "2")])?;
    if build_first {
        xml.empty("option", &[("name", "Build")])?;
    }
    xml.end("method")?;
    xml.end("configuration")?;
    xml.end("component")?;
    Ok(xml.finish())
}
