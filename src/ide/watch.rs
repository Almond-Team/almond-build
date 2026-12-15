use super::{Command, Generate, Report, Result, generate, saved_request, saved_request_id};
use crate::model::ProjectSpec;
use crate::output::Output;
use crate::process::Cancellation;
use crate::project_files::collect_files;
use crate::settings::{Tool, ToolPaths};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::fs;
use std::path::Path;
use std::time::{Duration, Instant};

#[cfg(not(windows))]
mod portable;
#[cfg(windows)]
mod win32;
#[cfg(not(windows))]
use portable::Watch;
#[cfg(windows)]
use win32::Watch;

struct Change {
    relevant: bool,
    rescan: bool,
}

const QUIET: Duration = Duration::from_millis(170);
const BURST: Duration = Duration::from_secs(1);

pub fn run(
    root: &Path,
    mut project: ProjectSpec,
    request: Option<String>,
    sink: &Output,
) -> Result<Value> {
    let cancellation = Cancellation::from_console()?;
    let (request, options) = {
        let _lock = crate::build::workspace_lock(root, &cancellation)?;
        super::recover_exports(root)?;
        let id = saved_request_id(root, request)?;
        let options = saved_request(root, Some(id.clone()))?;
        (id, options)
    };
    let tools = project.settings.cli.clone();
    let watcher = Watch::new(root)?;
    let initial = fingerprint(root, &project, &options, true)?;
    let first = generate(
        root,
        &mut project,
        Command::Refresh {
            request: Some(request.clone()),
            msbuild_flags: Default::default(),
        },
        &cancellation,
    )?;
    let mut active = State {
        inputs: initial,
        latest: first,
        updates: 0,
        rejected: 0,
        rescans: 0,
    };
    sink.watch_notice("watch_started", &json!({"message": "Watching the workspace for solution changes", "solution": active.latest.solution}), None)?;

    while !cancellation.requested() {
        let Some(mut change) = watcher.wait(QUIET)? else {
            continue;
        };
        let started = Instant::now();
        while let Some(time_left) = BURST.checked_sub(started.elapsed()) {
            let Some(next) = watcher.wait(QUIET.min(time_left))? else {
                break;
            };
            change.rescan |= next.rescan;
            change.relevant |= next.relevant;
        }
        if change.rescan {
            active.rescans += 1;
        }
        if cancellation.requested() || !(change.relevant || change.rescan) {
            continue;
        }
        match refresh(root, &tools, &request, &cancellation, &mut active) {
            Ok(true) => sink.watch_notice("solution_updated", &json!({"message": "Solution refreshed. Reload it in the IDE if requested", "solution": active.latest.solution, "changed_outputs": active.latest.changed_outputs}), None)?,
            Ok(false) => {},
            Err(_) if cancellation.requested() => break,
            Err(error) => {
                active.rejected += 1;
                sink.watch_notice("watch_rejected_inputs", &Value::Null, Some(error.as_ref()))?;
            }
        }
    }
    Ok(
        json!({"status": "stopped", "solution": active.latest.solution, "updates": active.updates,
              "rejected_inputs": active.rejected, "rescans": active.rescans}),
    )
}

struct State {
    inputs: blake3::Hash,
    latest: Report,
    updates: usize,
    rejected: usize,
    rescans: usize,
}

fn refresh(
    root: &Path,
    tools: &ToolPaths,
    request: &str,
    cancellation: &Cancellation,
    active: &mut State,
) -> Result<bool> {
    let mut project = crate::manifest::read(root)?;
    project.settings.cli = tools.clone();
    let options = saved_request(root, Some(request.to_owned()))?;
    let changed = fingerprint(root, &project, &options, true)?;
    if changed == active.inputs
        && (active
            .latest
            .solution
            .extension()
            .is_none_or(|ext| ext != "sln")
            || active.latest.solution.is_file())
    {
        return Ok(false);
    }
    let report = generate(
        root,
        &mut project,
        Command::Refresh {
            request: Some(request.to_owned()),
            msbuild_flags: Default::default(),
        },
        cancellation,
    )?;
    active.inputs = changed;
    let published = report.changed_outputs != 0;
    active.updates += usize::from(published);
    active.latest = report;
    Ok(published)
}

fn ignored(path: &Path) -> bool {
    let top = path
        .components()
        .next()
        .and_then(|part| part.as_os_str().to_str())
        .unwrap_or_default();
    matches!(
        top,
        ".git" | ".vs" | ".idea" | ".venv" | ".xmake" | "build" | "target" | "graphify-out"
    ) || top.starts_with("bazel-")
}

pub(super) fn fingerprint(
    root: &Path,
    project: &ProjectSpec,
    options: &Generate,
    locks: bool,
) -> Result<blake3::Hash> {
    let mut hash = blake3::Hasher::new();
    let mut add = |bytes: &[u8]| {
        hash.update(&(bytes.len() as u64).to_le_bytes());
        hash.update(bytes);
    };
    let backend = options.backend.unwrap_or(project.backend);
    let overrides = project.parse_options(&options.overrides)?;
    let profiles = match options.profile.as_deref() {
        Some(profile) => vec![project.profile(Some(profile))?.0],
        None => project.profiles.keys().map(String::as_str).collect(),
    };
    let targets = profiles
        .into_iter()
        .map(|name| project.resolve(Some(name), backend, &overrides))
        .collect::<std::result::Result<Vec<_>, _>>()?;
    add(&serde_json::to_vec(&(
        &project.name,
        &project.ide_projects,
        &project.solution_items,
        &project.project_guids,
        &project.launches,
        &targets,
    ))?);
    let tools: BTreeMap<_, _> = [
        Tool::Conan,
        Tool::ConanHome,
        Tool::Xmake,
        Tool::Bazel,
        Tool::ClangCl,
        Tool::VisualStudio,
    ]
    .into_iter()
    .enumerate()
    .map(|(index, tool)| {
        (
            index,
            project.settings.tool(tool, root).map(|row| row.value),
        )
    })
    .collect();
    add(&serde_json::to_vec(&tools)?);
    for file in locks
        .then_some(["conan.lock", "MODULE.bazel.lock"])
        .into_iter()
        .flatten()
        .chain(project.ide_projects.values().map(|row| row.path.as_str()))
    {
        add(file.as_bytes());
        if let Some(value) = crate::storage::current_hash(&root.join(file))? {
            add(value.as_bytes());
        }
    }
    for resolved in targets {
        for extension in resolved.extensions.values() {
            let (source, inputs) = crate::project_files::extension_paths(root, extension)?;
            for file in std::iter::once(source).chain(inputs) {
                add(file.as_os_str().as_encoded_bytes());
                add(blake3::hash(&fs::read(file)?).as_bytes());
            }
        }
        for (name, target) in resolved.targets {
            add(name.as_bytes());
            let (files, filters) = collect_files(root, &target)?;
            for path in files.keys().chain(&filters) {
                add(path.as_os_str().as_encoded_bytes());
            }
        }
    }
    if project.native {
        for entry in walkdir::WalkDir::new(root)
            .sort_by_file_name()
            .follow_links(false)
            .into_iter()
            .filter_entry(|entry| {
                entry.depth() == 0
                    || !ignored(entry.path().strip_prefix(root).expect("walk is rooted"))
            })
        {
            let entry = entry?;
            if !entry.file_type().is_file() {
                continue;
            }
            let relative = entry.path().strip_prefix(root)?;
            if project.manifest_inputs.contains(relative) {
                continue;
            }
            let ext = relative
                .extension()
                .and_then(|ext| ext.to_str())
                .unwrap_or_default();
            let name = relative
                .file_name()
                .and_then(|name| name.to_str())
                .unwrap_or_default();
            if matches!(
                ext,
                "cpp" | "cxx" | "cc" | "c" | "h" | "hpp" | "hxx" | "cppm" | "ixx" | "rc" | "natvis"
            ) {
                add(relative.as_os_str().as_encoded_bytes());
            } else if matches!(ext, "bzl" | "bazel" | "lua" | "py")
                || matches!(
                    name,
                    "BUILD" | ".bazelrc" | ".bazelignore" | "conanfile.txt"
                )
            {
                add(relative.as_os_str().as_encoded_bytes());
                add(blake3::hash(&fs::read(entry.path())?).as_bytes());
            }
        }
    }
    Ok(hash.finalize())
}
