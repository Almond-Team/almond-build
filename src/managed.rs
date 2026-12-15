use crate::bazel::Bazel;
use crate::build::{stage_for, workspace_lock};
use crate::conan::Conan;
use crate::model::{Backend, ProjectSpec, ResolvedProject};
use crate::process::{Cancellation, find_executable};
use crate::settings::Tool;
use crate::storage::{self, workspace_directory};
use crate::xmake::Xmake;
use clap::Args;
use serde::Serialize;
use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Args)]
pub struct Options {
    /// Check existing generated files without writing or starting a backend.
    #[arg(long)]
    check: bool,
    /// Restrict preparation to one profile.
    #[arg(long)]
    profile: Option<String>,
    /// Select a backend enabled in the workspace.
    #[arg(long)]
    backend: Option<Backend>,
    /// Override a declared option for the generated configurations.
    #[arg(long = "option", value_name = "NAME=VALUE")]
    overrides: Vec<String>,
    /// Disable Conan remotes. Local builds still require sources and tools.
    #[arg(long)]
    offline: bool,
    #[command(flatten)]
    packages: crate::conan::PackageBuild,
}

#[derive(Serialize)]
pub struct Report {
    check: bool,
    pub ready: bool,
    profiles: BTreeMap<String, Status>,
}

#[derive(Serialize)]
struct Status {
    prepared: bool,
    expected: Option<String>,
    applied: Option<String>,
    inventory: storage::Inspection,
}

#[derive(Debug, thiserror::Error)]
#[error(
    "managed files need preparation for profiles {profiles}; run the next build or project generate"
)]
pub struct CheckError {
    profiles: String,
    pub report: serde_json::Value,
}

pub fn execute(root: &Path, mut project: ProjectSpec, options: Options) -> Result<Report> {
    if project.native {
        return Err("project generate expects a managed workspace".into());
    }
    project.backend = options.backend.unwrap_or(project.backend);
    project.cli_options = project.parse_options(&options.overrides)?;
    let names = match options.profile.as_deref() {
        Some(profile) => vec![project.profile(Some(profile))?.0],
        None => project.profiles.keys().map(String::as_str).collect(),
    };
    if !options.check {
        let cancellation = Cancellation::from_console()?;
        let _lock = workspace_lock(root, &cancellation)?;
        for &name in &names {
            let resolved = project.resolve(Some(name), project.backend, &BTreeMap::new())?;
            if project.backend == Backend::Bazel {
                crate::bazel::managed::validate(&resolved)?;
            }
            let stage = workspace_directory(root, &stage_for(root, &project, name)?)?;
            let conan = Conan::new(
                root,
                &stage,
                options.offline,
                &project.settings,
                &cancellation,
            )?;
            let (graph, mut preparation, clang) =
                conan.prepare(&project, name, options.packages.enabled())?;
            match project.backend {
                Backend::Xmake => {
                    let xmake = Xmake::new(
                        root,
                        &stage,
                        None,
                        clang.as_ref(),
                        &project.settings,
                        &cancellation,
                        None,
                    )?;
                    xmake.prepare(&project, &resolved, &graph, &mut preparation, Vec::new())?;
                }
                Backend::Bazel => {
                    let mut bazel = Bazel::new(
                        root,
                        &stage,
                        &project.settings,
                        resolved.configuration,
                        options.offline,
                        &cancellation,
                    )?;
                    let candidate = crate::bazel::managed::stage(
                        root, &stage, &project, &resolved, &graph, &mut bazel,
                    )?;
                    bazel.execute("configure", None, Vec::new())?;
                    candidate.commit(&bazel, &project, &resolved, &mut preparation)?;
                }
            }
        }
    }
    let profiles = names
        .into_iter()
        .map(|name| -> Result<_> {
            let resolved = project.resolve(Some(name), project.backend, &BTreeMap::new())?;
            let directory = stage_for(root, &project, name)?;
            let inventory =
                storage::inspect_inventory(root, &directory.join("managed-inventory.json"))?;
            let expected = match fs::metadata(root.join("conan.lock")) {
                Ok(meta) if meta.is_file() => {
                    let tool = project
                        .settings
                        .tool(
                            match project.backend {
                                Backend::Xmake => Tool::Xmake,
                                Backend::Bazel => Tool::Bazel,
                            },
                            root,
                        )
                        .expect("backend default");
                    let executable = find_executable(tool.value.as_os_str(), root)?;
                    match project.backend {
                        Backend::Xmake => Some(input_key(root, &project, &resolved, &executable)?),
                        Backend::Bazel => crate::bazel::managed::check_key(
                            root,
                            &project,
                            &resolved,
                            &executable,
                        )?,
                    }
                }
                Ok(_) => return Err("conan.lock must be a regular file".into()),
                Err(error) if error.kind() == io::ErrorKind::NotFound => None,
                Err(error) => return Err(error.into()),
            };
            let applied = match fs::read_to_string(directory.join("managed-inputs.blake3")) {
                Ok(value) => Some(value),
                Err(error) if error.kind() == io::ErrorKind::NotFound => None,
                Err(error) => return Err(error.into()),
            };
            let prepared = expected.is_some()
                && expected == applied
                && !inventory.pending
                && inventory.missing.is_empty()
                && inventory.edited.is_empty();
            Ok((
                name.to_owned(),
                Status {
                    prepared,
                    expected,
                    applied,
                    inventory,
                },
            ))
        })
        .collect::<Result<BTreeMap<_, _>>>()?;
    let report = Report {
        check: options.check,
        ready: profiles.values().all(|row| row.prepared),
        profiles,
    };
    if !report.ready {
        let profiles = report
            .profiles
            .iter()
            .filter(|(_, row)| !row.prepared)
            .map(|(name, _)| name.as_str())
            .collect::<Vec<_>>()
            .join(", ");
        return Err(CheckError {
            profiles,
            report: serde_json::to_value(report)?,
        }
        .into());
    }
    Ok(report)
}

pub fn input_key(
    root: &Path,
    project: &ProjectSpec,
    resolved: &ResolvedProject<'_>,
    executable: &Path,
) -> Result<String> {
    let mut hash = blake3::Hasher::new();
    let mut add = |bytes: &[u8]| {
        hash.update(&(bytes.len() as u64).to_le_bytes());
        hash.update(bytes);
    };
    add(env!("CARGO_PKG_VERSION").as_bytes());
    match resolved.backend {
        Backend::Xmake => {
            add(include_bytes!("xmake.rs"));
            add(include_bytes!("xmake_extension.lua"));
            add(include_bytes!("xmake_metadata.lua"));
        }
        Backend::Bazel => {
            add(include_bytes!("bazel.rs"));
            add(include_bytes!("bazel/managed.rs"));
            add(include_bytes!("bazel/managed_repo.bzl"));
            add(include_bytes!(
                "../resources/templates/managed-bazel-targets.bzl.in"
            ));
        }
    }
    add(include_bytes!("conan.rs"));
    add(include_bytes!("conan/generate.py.in"));
    add(include_bytes!("conan/hook.py.in"));
    add(include_bytes!("../resources/config/windows-tools.json"));
    add(root.as_os_str().as_encoded_bytes());
    add(std::env::current_exe()?.as_os_str().as_encoded_bytes());
    add(&serde_json::to_vec(&(&project.name, resolved))?);
    add(&serde_json::to_vec(&(
        project.settings.xmake(),
        project.settings.bazel(),
        project.settings.conan_remote()?,
    ))?);
    add(crate::conan::sources::snapshot(root)?.key.as_bytes());
    if let Some(home) = project.settings.tool(Tool::ConanHome, root) {
        for name in crate::conan::HOME_INPUT_FILES {
            add(name.as_bytes());
            if let Some(hash) = storage::current_hash(&home.value.join(name))? {
                add(hash.as_bytes());
            }
        }
    }
    for extension in resolved.extensions.values() {
        let (source, inputs) = crate::project_files::extension_paths(root, extension)?;
        for path in std::iter::once(source).chain(inputs) {
            add(path.as_os_str().as_encoded_bytes());
            add(blake3::hash(&fs::read(path)?).as_bytes());
        }
    }
    if resolved.backend == Backend::Xmake {
        for target in resolved.targets.values() {
            if let Some(split) = crate::project_files::split_precompiled_sources(root, target)? {
                add(&serde_json::to_vec(&split)?);
            }
        }
    }
    add(&fs::read(root.join("conan.lock"))?);
    let paths = [Tool::Conan, Tool::ClangCl].into_iter().filter_map(|tool| {
        project.settings.tool(tool, root).map(|row| {
            crate::process::find_executable(row.value.as_os_str(), root).unwrap_or(row.value)
        })
    });
    let visual_studio = project
        .settings
        .tool(Tool::VisualStudio, root)
        .map(|row| row.value);
    let mut msvc = Vec::new();
    if let Some(installation) = &visual_studio {
        let host = installation
            .join("VC/Tools/MSVC")
            .join(crate::toolchain::windows()?.msvc_toolset)
            .join("bin/Hostx64/x64");
        msvc.extend(["cl.exe", "link.exe", "lib.exe"].map(|tool| host.join(tool)));
        msvc.push(installation.join("VC/Auxiliary/Build/vcvarsall.bat"));
    }
    for path in std::iter::once(executable.to_owned())
        .chain(paths)
        .chain(visual_studio)
        .chain(msvc)
    {
        add(path.as_os_str().as_encoded_bytes());
        if let Ok(metadata) = path.metadata()
            && metadata.is_file()
        {
            add(&metadata.len().to_le_bytes());
            if let Ok(modified) = metadata.modified()?.duration_since(std::time::UNIX_EPOCH) {
                add(&modified.as_nanos().to_le_bytes());
            }
        }
    }
    let bazel_environment =
        (resolved.backend == Backend::Bazel).then_some("ALMOND_BAZEL_OUTPUT_ROOT");
    for variable in project
        .environment_inputs
        .iter()
        .map(String::as_str)
        .chain(["PATH", "CC", "CXX", "CONAN_DEFAULT_PROFILE"])
        .chain(bazel_environment)
    {
        add(variable.as_bytes());
        if let Some(value) = std::env::var_os(variable) {
            add(&[1]);
            add(value.as_encoded_bytes());
        } else {
            add(&[0]);
        }
    }
    Ok(hash.finalize().to_hex().to_string())
}

pub fn stamp(stage: &Path) -> PathBuf {
    stage.join("managed-inputs.blake3")
}
