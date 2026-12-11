use super::Result;
use crate::bazel::Bazel;
use crate::model::{Backend, ProjectSpec};
use crate::process::{self, Cancellation};
use crate::settings::Tool;
use crate::storage;
use clap::Subcommand;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File};
use std::path::{Path, PathBuf};

const LOCK: &str = "MODULE.bazel.lock";

#[derive(Subcommand)]
pub enum Command {
    /// Validate the active module lock without updating it.
    Check {
        #[arg(long)]
        offline: bool,
    },
    /// Resolve a candidate in a separate workspace.
    #[command(visible_alias = "update")]
    Preview {
        #[arg(long)]
        offline: bool,
    },
    /// Replace the lock using a previously reviewed candidate.
    Apply { id: String },
}

#[derive(Eq, PartialEq, Serialize, Deserialize)]
struct Inputs {
    active_lock: Option<String>,
    executable: PathBuf,
    executable_digest: String,
    generated_module: Option<String>,
    files: BTreeMap<PathBuf, String>,
}

#[derive(Serialize, Deserialize)]
struct Candidate {
    before: Inputs,
    lock: String,
}

impl Candidate {
    fn id(&self) -> Result<String> {
        Ok(digest(&serde_json::to_vec(self)?))
    }
}

pub fn execute(root: &Path, project: &ProjectSpec, command: Command) -> Result<Value> {
    if !project.backends.contains(&Backend::Bazel) {
        return Err("Bzlmod review expects a workspace with Bazel enabled".into());
    }
    let cancellation = Cancellation::from_console()?;
    let _guard = crate::build::workspace_lock(root, &cancellation)?;
    let review = storage::workspace_directory(root, Path::new("build/almond/bzlmod-review"))?;
    let inventory = review.join("applied.json");
    storage::recover(root, &inventory)?;
    let before = capture(root, project)?;
    let lock = root.join(LOCK);
    if let Command::Apply { id } = command {
        if id.len() != 64 || !id.bytes().all(|byte| byte.is_ascii_hexdigit()) {
            return Err("expected a Bzlmod candidate ID from a preview".into());
        }
        let candidate: Candidate =
            serde_json::from_slice(&fs::read(review.join(format!("{id}.json")))?)?;
        if candidate.id()? != id {
            return Err("Bzlmod candidate contents were modified".into());
        }
        let mut baseline = candidate.before;
        if baseline != before {
            baseline.active_lock = Some(digest(candidate.lock.as_bytes()));
            if baseline == before {
                return Ok(json!({"status": "applied", "id": id, "changed": 0, "lock": lock}));
            }
            return Err(super::review::Stale.into());
        }
        let previous = BTreeMap::from([(PathBuf::from(LOCK), before.active_lock)]);
        let changed = storage::publish_with_baseline(
            root,
            &inventory,
            BTreeMap::from([(lock.clone(), candidate.lock.into_bytes())]),
            &previous,
        )?;
        return Ok(json!({"status": "applied", "id": id, "changed": changed, "lock": lock}));
    }

    let (update, offline) = match command {
        Command::Check { offline } => (false, offline),
        Command::Preview { offline } => (true, offline),
        Command::Apply { .. } => unreachable!("apply handled above"),
    };
    if !update && before.active_lock.is_none() {
        return Err("MODULE.bazel.lock is missing; use almond deps bzlmod preview".into());
    }
    let (_, profile) = project.profile(None)?;
    let mut bazel = Bazel::new(
        root,
        &review,
        &project.settings,
        profile,
        offline,
        &cancellation,
    )?;
    let scratch = tempfile::Builder::new()
        .prefix("workspace-")
        .tempdir_in(&review)?;
    if let Some(module) = &before.generated_module {
        fs::write(scratch.path().join("MODULE.bazel"), module)?;
        fs::write(scratch.path().join("BUILD.bazel"), "")?;
        fs::write(
            scratch.path().join("almond-config.bzl"),
            include_str!("../bazel/managed_repo.bzl"),
        )?;
        fs::write(scratch.path().join("almond-selection.json"), "{}")?;
        fs::write(scratch.path().join("almond-components.json"), "{}")?;
        bazel.use_managed_workspace(scratch.path().to_owned(), false);
    } else if update {
        for path in before.files.keys() {
            let destination = scratch.path().join(path);
            fs::create_dir_all(destination.parent().expect("mirrored file directory"))?;
            fs::copy(root.join(path), destination)?;
        }
        bazel.use_module_workspace(scratch.path().to_owned());
    }
    let previous = before
        .active_lock
        .as_ref()
        .map(|_| fs::read_to_string(&lock))
        .transpose()?;
    if let Some(contents) = &previous
        && bazel.lockfile() != lock
    {
        fs::write(bazel.lockfile(), contents)?;
    }
    bazel.module_dependencies(update)?;
    let mut current = crate::manifest::read(root)?;
    current.settings.cli = project.settings.cli.clone();
    if capture(root, &current)? != before {
        return Err(super::review::Stale.into());
    }
    if !update {
        return Ok(json!({"status": "valid", "lock": lock}));
    }
    let candidate = Candidate {
        before,
        lock: fs::read_to_string(bazel.lockfile())?,
    };
    let changes = registry_diff(previous.as_deref(), &candidate.lock)?;
    let id = candidate.id()?;
    let receipt = review.join(format!("{id}.json"));
    storage::write_if_changed(&receipt, &serde_json::to_vec_pretty(&candidate)?)?;
    Ok(json!({"status": "preview", "id": id, "candidate": receipt, "registry_changes": changes}))
}

fn capture(root: &Path, project: &ProjectSpec) -> Result<Inputs> {
    let tool = project
        .settings
        .tool(Tool::Bazel, root)
        .expect("Bazel default");
    let executable = process::find_executable(tool.value.as_os_str(), root)?;
    let generated_module = (!project.native)
        .then(|| crate::bazel::managed::module_definition(project))
        .transpose()?;
    let paths = if project.native {
        native_files(root)?
    } else {
        project.manifest_inputs.clone()
    };
    let files = paths
        .into_iter()
        .map(|path| Ok((path.clone(), file_digest(&root.join(path))?)))
        .collect::<Result<_>>()?;
    Ok(Inputs {
        active_lock: storage::current_hash(&root.join(LOCK))?,
        executable_digest: file_digest(&executable)?,
        executable,
        generated_module,
        files,
    })
}

fn native_files(root: &Path) -> Result<BTreeSet<PathBuf>> {
    if !root.join("MODULE.bazel").is_file() {
        return Err("a native Bazel workspace needs MODULE.bazel".into());
    }
    let mut paths = BTreeSet::new();
    for entry in walkdir::WalkDir::new(root)
        .follow_links(false)
        .into_iter()
        .filter_entry(|entry| {
            entry.depth() != 1
                || !matches!(
                    entry.file_name().to_str(),
                    Some("build" | ".git" | ".vs" | ".idea")
                )
        })
    {
        let entry = entry?;
        let relative = entry.path().strip_prefix(root)?;
        if relative == Path::new(LOCK) {
            continue;
        }
        if entry.file_type().is_file() {
            paths.insert(relative.to_owned());
        }
    }
    Ok(paths)
}

fn registry_diff(before: Option<&str>, after: &str) -> Result<Vec<Value>> {
    fn registry(text: &str) -> Result<BTreeMap<String, Value>> {
        let lock: Value = serde_json::from_str(text)?;
        Ok(serde_json::from_value(
            lock.get("registryFileHashes")
                .cloned()
                .unwrap_or_else(|| json!({})),
        )?)
    }
    let old = before.map(registry).transpose()?.unwrap_or_default();
    let new = registry(after)?;
    Ok(old
        .keys()
        .chain(new.keys())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .filter(|url| old.get(*url) != new.get(*url))
        .map(|url| json!({"url": url, "before": old.get(url), "after": new.get(url)}))
        .collect())
}

fn digest(contents: &[u8]) -> String {
    blake3::hash(contents).to_hex().to_string()
}

fn file_digest(path: &Path) -> Result<String> {
    let mut hash = blake3::Hasher::new();
    hash.update_reader(File::open(path)?)?;
    Ok(hash.finalize().to_hex().to_string())
}
