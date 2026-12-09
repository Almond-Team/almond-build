mod edit;

use super::{Command, Result};
use crate::conan::Conan;
use crate::conan::sources::{self, Editable, Vendor, VendorSource, editable};
use crate::model::ProjectSpec;
use crate::process::Cancellation;
use crate::settings::Tool;
use crate::storage;
use clap::{Args, Subcommand};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};

const LOCK: &str = "conan.lock";
const VENDOR: &str = "almond-vendor.json";

#[derive(Subcommand)]
pub enum Lock {
    /// Create a lock for all declared profiles if no active lock exists.
    Create {
        #[arg(long)]
        offline: bool,
    },
    /// Check that the active lock covers all declared profiles.
    Check {
        #[arg(long)]
        offline: bool,
    },
    /// Resolve a candidate across all profiles and show the lock changes.
    Preview {
        /// Remove lock entries that no profile uses.
        #[arg(long)]
        clean: bool,
        #[arg(long)]
        offline: bool,
    },
    /// Apply a candidate if its reviewed inputs are still current.
    Apply { id: String },
}

#[derive(Args)]
pub struct Add {
    /// Conan recipe reference, including its version or range.
    reference: String,
    /// Declare a build tool requirement instead of a host requirement.
    #[arg(long)]
    build: bool,
    /// Bind a component to a project target, optionally with public visibility.
    #[arg(long = "bind", value_name = "TARGET=COMPONENT[:public|private]")]
    bindings: Vec<String>,
    /// Set an option on the package in the matching Conan profile.
    #[arg(long = "option", value_name = "NAME=VALUE")]
    options: Vec<String>,
    #[arg(long)]
    offline: bool,
}

#[derive(Args)]
pub struct Remove {
    /// Package name without a version.
    package: String,
    #[arg(long)]
    build: bool,
    #[arg(long)]
    offline: bool,
}

#[derive(Args)]
pub struct Update {
    /// Package name without a version, or omit to refresh the entire lock.
    package: Option<String>,
    #[arg(long)]
    offline: bool,
}

#[derive(Subcommand)]
pub enum PackageOptions {
    /// Show workspace-wide Conan option assignments.
    Show,
    /// Preview changing a Conan option and resolving it against the lock.
    Set {
        /// Assignment in the form library/*:shared=True.
        assignment: String,
        #[arg(long)]
        offline: bool,
    },
}

#[derive(Debug, thiserror::Error)]
#[error(
    "dependency candidate is stale: a lock, declaration, environment input, or tool setting changed; preview again"
)]
pub struct Stale;

#[derive(Clone, Serialize, Deserialize, PartialEq, Eq)]
struct Snapshot {
    files: BTreeMap<PathBuf, Option<String>>,
    environment: BTreeMap<String, Option<String>>,
    configuration: String,
    sources: String,
}

#[derive(Serialize, Deserialize)]
struct Plan {
    before: Snapshot,
    changes: BTreeMap<PathBuf, String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    vendor: Option<VendorInput>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    editable: Option<EditableInput>,
}

#[derive(Serialize, Deserialize)]
struct VendorInput {
    path: PathBuf,
    digest: String,
    sources_after: String,
}

#[derive(Serialize, Deserialize)]
struct EditableInput {
    reference: String,
    revision: editable::Revision,
    digest: String,
    sources_after: String,
}

impl Plan {
    fn identity(&self) -> Result<String> {
        Ok(digest(&serde_json::to_vec(self)?))
    }
}

pub fn execute(root: &Path, project: ProjectSpec, command: Command) -> Result<Value> {
    let cancellation = Cancellation::from_console()?;
    let _lock = crate::build::workspace_lock(root, &cancellation)?;
    let directory =
        storage::workspace_directory(root, Path::new("build/almond/dependency-review"))?;
    let inventory = directory.join("applied.json");
    storage::recover(root, &inventory)?;
    let mut active = crate::manifest::read(root)?;
    active.settings.cli = project.settings.cli;
    if active.legacy.is_some()
        && !matches!(
            &command,
            Command::Lock { .. } | Command::Update(_) | Command::Options { .. }
        )
    {
        return Err(
            "use the TOML dependency declarations directly, then preview and apply the lock update"
                .into(),
        );
    }
    let mut before = capture(root, &active)?;
    let create = matches!(
        &command,
        Command::Lock {
            action: Lock::Create { .. }
        }
    );
    let check = matches!(
        &command,
        Command::Lock {
            action: Lock::Check { .. }
        }
    );
    let lock_path = root.join(LOCK);
    if check && !lock_path.is_file() {
        return Err("conan.lock is missing; use deps lock create".into());
    }
    if let Command::Lock {
        action: Lock::Apply { id },
    } = command
    {
        return apply(root, &inventory, &active, before, &id, &cancellation);
    }
    let mut editable_action = None;
    let (clean, mut update, offline, edit, vendor) = match command {
        Command::Lock {
            action: Lock::Preview { clean, offline },
        } => (clean, None, offline, None, None),
        Command::Lock {
            action: Lock::Create { offline } | Lock::Check { offline },
        } => (false, None, offline, None, None),
        Command::Add(add) => {
            let offline = add.offline;
            (false, None, offline, Some(edit::Edit::Add(add)), None)
        }
        Command::Remove(remove) => {
            let offline = remove.offline;
            (true, None, offline, Some(edit::Edit::Remove(remove)), None)
        }
        Command::Options {
            action:
                PackageOptions::Set {
                    assignment,
                    offline,
                },
        } => {
            let (name, value) = assignment
                .split_once('=')
                .ok_or("expected an assignment NAME=VALUE")?;
            crate::manifest::dependency_file::validate_option(name, value)?;
            if active.legacy.is_some() {
                return Ok(
                    json!({"status":"manual-edit", "file":"almond.toml", "table":"dependencies.options", "option":name, "value":value}),
                );
            }
            (
                true,
                None,
                offline,
                Some(edit::Edit::Option(name.into(), value.into())),
                None,
            )
        }
        Command::Update(update) => {
            let package = match update.package {
                Some(package) => {
                    edit::validate_package(&package)?;
                    package
                }
                None => "*".to_owned(),
            };
            (true, Some(package), update.offline, None, None)
        }
        Command::Vendor {
            action: Vendor::Add(add),
        } => (false, None, add.offline, None, Some(Vendor::Add(add))),
        Command::Vendor {
            action: Vendor::Update(change),
        } => (
            true,
            None,
            change.offline,
            None,
            Some(Vendor::Update(change)),
        ),
        Command::Editable { action } => {
            let offline = action.offline();
            editable_action = Some(action);
            (false, None, offline, None, None)
        }
        _ => unreachable!("handled by dependency graph or apply"),
    };
    let mut changes = BTreeMap::new();
    if let Some(edit) = edit {
        let Some(path) = active.dependency_file.clone() else {
            return edit.fragment(active.native);
        };
        let edited = edit.apply(&fs::read_to_string(root.join(&path))?)?;
        active.dependencies = crate::manifest::dependency_file::parse(&edited)?;
        active.validate_targets()?;
        changes.insert(path, edited);
    }
    let conan = Conan::new(root, &directory, offline, &active.settings, &cancellation)?;
    let mut sources = sources::snapshot(root)?;
    let mut vendor_input = None;
    if let Some(action) = vendor {
        let Some(dependency_file) = active.dependency_file.clone() else {
            return Err("vendor add and update need an editable dependencyfile in almond.lua; declare the vendor and requirement in the workspace files to keep Lua or Conan in control".into());
        };
        let mut records = sources.vendors;
        let (expected, path, bindings, options) = match action {
            Vendor::Add(add) => (None, add.source, add.bindings, add.options),
            Vendor::Update(change) => {
                let old = records.get(&change.name).ok_or("unknown vendor package")?;
                (
                    Some(change.name),
                    change.source.unwrap_or_else(|| old.path.clone()),
                    Vec::new(),
                    Vec::new(),
                )
            }
            _ => unreachable!("vendor edit"),
        };
        let digest = sources::source_digest(root, &path)?;
        let reference = conan.export_vendor_source(&path)?;
        let name = reference
            .split_once('/')
            .ok_or("Conan export did not return a recipe reference")?
            .0
            .to_owned();
        edit::validate_package(&name)?;
        if expected.as_deref().is_some_and(|expected| expected != name)
            || expected.is_none() && records.contains_key(&name)
        {
            return Err(format!(
                "vendor recipe {name:?} does not match the requested registration"
            )
            .into());
        }
        let contents = fs::read_to_string(root.join(&dependency_file))?;
        let exists = active
            .dependencies
            .host
            .iter()
            .any(|row| row.reference.starts_with(&format!("{name}/")));
        let edited = if exists && expected.is_some() {
            edit::replace_host(&contents, &name, &reference)?
        } else {
            edit::Edit::Add(Add {
                reference: reference.clone(),
                build: false,
                bindings,
                options,
                offline,
            })
            .apply(&contents)?
        };
        if expected.is_some() || exists {
            update = Some(name.clone());
        }
        active.dependencies = crate::manifest::dependency_file::parse(&edited)?;
        active.validate_targets()?;
        records.insert(
            name,
            VendorSource {
                path: path.clone(),
                reference,
            },
        );
        changes.insert(dependency_file, edited);
        changes.insert(
            VENDOR.into(),
            format!("{}\n", serde_json::to_string_pretty(&records)?),
        );
        sources = sources::snapshot_with_vendors(root, records)?;
        vendor_input = Some(VendorInput {
            path,
            digest,
            sources_after: sources.key.clone(),
        });
    }
    let mut editable_input = None;
    let mut apply_editable = false;
    if let Some(action) = editable_action {
        let mut records = editable::mapping(root)?;
        match action {
            Editable::Add(add) => {
                let (name, _) = add
                    .reference
                    .split_once('/')
                    .ok_or("include a Conan version in --conan-ref")?;
                edit::validate_package(name)?;
                let path = add
                    .path
                    .clone()
                    .unwrap_or_else(|| Path::new("vendor").join(name));
                if records.keys().any(|reference| {
                    reference
                        .split_once('/')
                        .is_some_and(|(package, _)| package == name)
                }) || records.values().any(|existing| existing == &path)
                {
                    return Err("this editable package or path is already declared".into());
                }
                let binding = EditBinding::new(&active, &add)?;
                if let EditBinding::Fragment(fragment) = binding {
                    return Ok(fragment);
                }
                if let EditBinding::File(dependency_file, edit) = binding {
                    let edited = edit.apply(&fs::read_to_string(root.join(&dependency_file))?)?;
                    active.dependencies = crate::manifest::dependency_file::parse(&edited)?;
                    active.validate_targets()?;
                    changes.insert(dependency_file, edited);
                }
                let pinned = editable::prepare_add(root, &path, &add, &cancellation)?;
                before.files.insert(
                    ".gitmodules".into(),
                    storage::current_hash(&root.join(".gitmodules"))?,
                );
                if active.native {
                    conan.export_native_integration()?;
                }
                let exported = conan.export_vendor_source(&path)?;
                validate_editable_reference(&add.reference, &exported)?;
                let digest = sources::source_digest(root, &path)?;
                records.insert(add.reference.clone(), path.clone());
                changes.insert(
                    editable::MANIFEST.into(),
                    format!("{}\n", serde_json::to_string_pretty(&records)?),
                );
                sources = sources::snapshot_with_editables(root, sources.vendors, records)?;
                editable_input = Some(EditableInput {
                    reference: add.reference,
                    revision: editable::Revision {
                        path,
                        previous: pinned.clone(),
                        next: pinned,
                    },
                    digest,
                    sources_after: sources.key.clone(),
                });
            }
            Editable::Update(options) => {
                let (reference, path) = editable::select(&records, &options.name)?;
                let revision = editable::resolve_revision(root, path, &options, &cancellation)?;
                if revision.previous == revision.next {
                    return Ok(json!({"status":"unchanged", "commit":revision.previous}));
                }
                if active.native {
                    conan.export_native_integration()?;
                }
                let (exported, digest) = editable::export_revision(&conan, &revision)?;
                validate_editable_reference(reference, &exported)?;
                update = Some(
                    reference
                        .split_once('/')
                        .ok_or("invalid editable reference")?
                        .0
                        .to_owned(),
                );
                sources.replace_digest(path, digest.clone())?;
                apply_editable = !options.preview;
                editable_input = Some(EditableInput {
                    reference: reference.to_owned(),
                    revision,
                    digest,
                    sources_after: sources.key.clone(),
                });
            }
            _ => unreachable!("other editable commands are handled before review"),
        }
    }
    let resolve = || {
        conan.review_lock(
            &active,
            clean || update.is_some(),
            update.as_deref(),
            &sources,
        )
    };
    let candidate = String::from_utf8(if let Some(input) = &editable_input {
        editable::review_without_registration(
            &conan,
            &input.reference,
            &input.revision.path,
            resolve,
        )?
    } else {
        resolve()?
    })?;
    let lock_diff = compare_lock(root, &candidate)?;
    changes.insert(PathBuf::from(LOCK), candidate);

    let mut current = crate::manifest::read(root)?;
    current.settings.cli = active.settings.cli;
    if capture(root, &current)? != before {
        return Err(Stale.into());
    }
    if check || create && lock_path.is_file() {
        if !lock_diff.added.is_empty() || !lock_diff.removed.is_empty() {
            return Err(
                "conan.lock differs from the resolved configuration; use deps lock preview".into(),
            );
        }
        return Ok(json!({"status": "valid", "lockfile": lock_path, "changed": 0}));
    }
    if let Some(input) = &vendor_input
        && sources::source_digest(root, &input.path)? != input.digest
    {
        return Err(Stale.into());
    }
    let plan = Plan {
        before,
        changes,
        vendor: vendor_input,
        editable: editable_input,
    };
    let id = plan.identity()?;
    let path = directory.join(format!("{id}.json"));
    storage::write_if_changed(&path, &serde_json::to_vec_pretty(&plan)?)?;
    if create || apply_editable {
        return apply(root, &inventory, &current, plan.before, &id, &cancellation);
    }
    Ok(
        json!({ "status": "preview", "id": id, "candidate": path, "lock_diff": lock_diff,
        "files": plan.changes.keys().collect::<Vec<_>>(), "profiles": current.profiles.keys().collect::<Vec<_>>(),
        "git": plan.editable.as_ref().map(|input| &input.revision) }),
    )
}

fn apply(
    root: &Path,
    inventory: &Path,
    project: &ProjectSpec,
    before: Snapshot,
    id: &str,
    cancellation: &Cancellation,
) -> Result<Value> {
    if id.len() != 64 || !id.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err("expected a dependency candidate ID from a preview".into());
    }
    let path = inventory.with_file_name(format!("{id}.json"));
    let plan: Plan = serde_json::from_slice(&fs::read(&path)?)?;
    if plan.identity()? != id {
        return Err("dependency candidate contents were modified".into());
    }
    let lock = Path::new(LOCK);
    let vendor = Path::new(VENDOR);
    if !plan.changes.contains_key(lock)
        || plan.changes.keys().any(|file| {
            file != lock
                && !(file == vendor && plan.vendor.is_some())
                && !(file == Path::new(editable::MANIFEST) && plan.editable.is_some())
                && project.dependency_file.as_ref() != Some(file)
        })
    {
        return Err(
            "dependency candidate would modify files outside the current dependency declarations"
                .into(),
        );
    }
    if let Some(input) = &plan.vendor
        && sources::source_digest(root, &input.path).ok().as_deref() != Some(input.digest.as_str())
    {
        return Err(Stale.into());
    }
    if plan.before != before {
        let mut applied = plan.before.clone();
        if let Some(input) = &plan.vendor {
            applied.sources.clone_from(&input.sources_after);
        }
        if let Some(input) = &plan.editable {
            applied.sources.clone_from(&input.sources_after);
        }
        let completing_git_update = plan.editable.as_ref().is_some_and(|input| {
            input.revision.previous != input.revision.next && applied == before
        });
        if !completing_git_update {
            for (file, contents) in &plan.changes {
                applied
                    .files
                    .insert(file.clone(), Some(digest(contents.as_bytes())));
            }
            if applied != before {
                return Err(Stale.into());
            }
            if let Some(input) = &plan.editable {
                check_editable(root, input, cancellation)?;
            }
            return Ok(json!({ "status": "applied", "id": id, "changed": 0 }));
        }
    }
    if let Some(input) = &plan.editable {
        check_editable(root, input, cancellation)?;
    }
    let outputs = plan
        .changes
        .into_iter()
        .map(|(file, contents)| (root.join(file), contents.into_bytes()))
        .collect();
    let count = storage::publish_with_baseline(root, inventory, outputs, &before.files)?;
    Ok(json!({ "status": "applied", "id": id, "changed": count }))
}

fn check_editable(root: &Path, input: &EditableInput, cancellation: &Cancellation) -> Result<()> {
    input.revision.checkout(root, cancellation)?;
    if sources::source_digest(root, &input.revision.path)? != input.digest {
        return Err(Stale.into());
    }
    Ok(())
}

fn validate_editable_reference(expected: &str, exported: &str) -> Result<()> {
    if exported.split('#').next() != Some(expected) {
        return Err(format!("editable exports {exported}, expected {expected}").into());
    }
    Ok(())
}

enum EditBinding {
    Existing,
    File(PathBuf, edit::Edit),
    Fragment(Value),
}

impl EditBinding {
    fn new(project: &ProjectSpec, add: &editable::Add) -> Result<Self> {
        let name = add
            .reference
            .split_once('/')
            .ok_or("invalid editable reference")?
            .0;
        if let Some(existing) = project.dependencies.host.iter().find(|row| {
            row.reference
                .split_once('/')
                .is_some_and(|(package, _)| package == name)
        }) {
            validate_editable_reference(&add.reference, &existing.reference)?;
            if !add.options.is_empty() || !add.bindings.is_empty() {
                return Err(
                    "update bindings and options in the existing dependency declaration".into(),
                );
            }
            return Ok(Self::Existing);
        }
        let edit = edit::Edit::Add(Add {
            reference: add.reference.clone(),
            build: false,
            bindings: add.bindings.clone(),
            options: add.options.clone(),
            offline: add.offline,
        });
        if let Some(path) = project.dependency_file.clone() {
            Ok(Self::File(path, edit))
        } else if project.native && add.bindings.is_empty() && add.options.is_empty() {
            Ok(Self::Existing)
        } else {
            Ok(Self::Fragment(edit.fragment(project.native)?))
        }
    }
}

fn capture(root: &Path, project: &ProjectSpec) -> Result<Snapshot> {
    let mut paths = project.manifest_inputs.clone();
    paths.extend(
        [
            LOCK,
            "almond.lua",
            "almond.local.toml",
            "almond-requires.json",
            "MODULE.bazel.lock",
            VENDOR,
            editable::MANIFEST,
            ".gitmodules",
        ]
        .map(PathBuf::from),
    );
    if project.native {
        paths.extend(["conanfile.py", "conanfile.txt"].map(PathBuf::from));
    }
    let files = paths
        .into_iter()
        .map(|path| {
            let actual = storage::current_hash(&root.join(&path))?;
            Ok((path, actual))
        })
        .collect::<Result<_>>()?;
    let variables = project
        .environment_inputs
        .iter()
        .map(String::as_str)
        .chain(["PATH", "CC", "CXX", "CONAN_DEFAULT_PROFILE"]);
    let environment = variables
        .map(|variable| {
            (
                variable.to_owned(),
                std::env::var_os(variable).map(|value| digest(value.as_encoded_bytes())),
            )
        })
        .collect();
    let tools: Vec<_> = [
        Tool::Conan,
        Tool::ConanHome,
        Tool::ClangCl,
        Tool::VisualStudio,
    ]
    .into_iter()
    .map(|tool| {
        project
            .settings
            .tool(tool, root)
            .map(|setting| setting.value)
    })
    .collect();
    let resolved = project
        .profiles
        .keys()
        .map(|name| project.resolve_default(Some(name), project.backend))
        .collect::<std::result::Result<Vec<_>, _>>()?;
    let configuration = digest(&serde_json::to_vec(&(
        env!("CARGO_PKG_VERSION"),
        tools,
        resolved
            .iter()
            .map(|profile| profile.configuration)
            .collect::<Vec<_>>(),
    ))?);
    Ok(Snapshot {
        files,
        environment,
        configuration,
        sources: crate::conan::sources::snapshot(root)?.key,
    })
}

#[derive(Serialize)]
struct LockDiff {
    added: Vec<(String, String)>,
    removed: Vec<(String, String)>,
}

fn compare_lock(root: &Path, candidate: &str) -> Result<LockDiff> {
    fn refs(text: &str) -> Result<BTreeSet<(String, String)>> {
        let value: Value = serde_json::from_str(text)?;
        let object = value.as_object().ok_or("expected a Conan lock object")?;
        Ok(object
            .iter()
            .filter_map(|(context, statements)| statements.as_array().map(|rows| (context, rows)))
            .flat_map(|(context, rows)| {
                rows.iter().filter_map(|row| {
                    row.as_str()
                        .map(|reference| (context.to_owned(), reference.to_owned()))
                })
            })
            .collect())
    }
    let path = root.join(LOCK);
    let before = if path.try_exists()? {
        refs(&fs::read_to_string(path)?)?
    } else {
        BTreeSet::new()
    };
    let after = refs(candidate)?;
    Ok(LockDiff {
        added: after.difference(&before).cloned().collect(),
        removed: before.difference(&after).cloned().collect(),
    })
}

fn digest(bytes: &[u8]) -> String {
    blake3::hash(bytes).to_hex().to_string()
}
