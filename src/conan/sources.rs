use super::{Conan, Result, hash_field};
use crate::process::{self, Cancellation, CommandSpec};
use clap::{Args, Subcommand};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::ffi::OsString;
use std::fs::{self, File};
use std::io;
use std::path::{Path, PathBuf};
use std::time::Duration;

pub mod editable;

#[derive(Subcommand)]
pub enum Vendor {
    /// List pinned local Conan package sources.
    List,
    /// Export the pinned recipes to the configured Conan cache.
    Sync { name: Option<String> },
    /// Preview registering a local Conan recipe and adding its requirement.
    Add(VendorAdd),
    /// Preview refreshing a recipe revision, optionally from a different workspace path.
    Update(VendorUpdate),
}

#[derive(Args)]
pub struct VendorAdd {
    pub source: PathBuf,
    #[arg(long = "bind", value_name = "TARGET=COMPONENT[:public|private]")]
    pub bindings: Vec<String>,
    #[arg(long = "option", value_name = "NAME=VALUE")]
    pub options: Vec<String>,
    #[arg(long)]
    pub offline: bool,
}

#[derive(Args)]
pub struct VendorUpdate {
    pub name: String,
    #[arg(long = "from")]
    pub source: Option<PathBuf>,
    #[arg(long)]
    pub offline: bool,
}

#[derive(Subcommand)]
pub enum Editable {
    /// Show Git submodules and their active Conan registrations.
    Status {
        #[arg(long)]
        offline: bool,
    },
    /// Check out the revisions recorded in the Git index.
    Sync(EditableSelection),
    /// Check out the pinned submodules and register them with Conan.
    Enable(EditableSelection),
    /// Remove this workspace's active Conan registrations.
    Disable(EditableSelection),
    /// Add a Git submodule and preview its Conan declaration and lock.
    Add(editable::Add),
    /// Preview a new pinned commit for a declared editable.
    Update(editable::Update),
}

#[derive(Args)]
pub struct EditableSelection {
    name: Option<String>,
    #[arg(long)]
    offline: bool,
}

impl Editable {
    pub fn offline(&self) -> bool {
        match self {
            Self::Status { offline } => *offline,
            Self::Sync(selection) | Self::Enable(selection) | Self::Disable(selection) => {
                selection.offline
            }
            Self::Add(options) => options.offline,
            Self::Update(options) => options.offline,
        }
    }
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct VendorSource {
    pub path: PathBuf,
    pub reference: String,
}

#[derive(Default)]
pub struct Snapshot {
    pub key: String,
    pub vendors: BTreeMap<String, VendorSource>,
    pub editables: BTreeMap<String, PathBuf>,
    trees: BTreeMap<PathBuf, String>,
}

pub fn snapshot(root: &Path) -> Result<Snapshot> {
    let vendors: BTreeMap<String, VendorSource> = read(&root.join("almond-vendor.json"))?;
    snapshot_with_vendors(root, vendors)
}

pub fn snapshot_with_vendors(
    root: &Path,
    vendors: BTreeMap<String, VendorSource>,
) -> Result<Snapshot> {
    snapshot_with_editables(root, vendors, editable::mapping(root)?)
}

pub fn snapshot_with_editables(
    root: &Path,
    vendors: BTreeMap<String, VendorSource>,
    editables: BTreeMap<String, PathBuf>,
) -> Result<Snapshot> {
    let mut trees = BTreeMap::new();
    for path in vendors
        .values()
        .map(|row| &row.path)
        .chain(editables.values())
    {
        if trees.contains_key(path) {
            continue;
        }
        trees.insert(path.to_owned(), source_digest(root, path)?);
    }
    let mut snapshot = Snapshot {
        key: String::new(),
        vendors,
        editables,
        trees,
    };
    snapshot.set_key()?;
    Ok(snapshot)
}

impl Snapshot {
    fn set_key(&mut self) -> Result<()> {
        self.key = blake3::hash(&serde_json::to_vec(&(
            &self.vendors,
            &self.editables,
            &self.trees,
        ))?)
        .to_hex()
        .to_string();
        Ok(())
    }

    pub fn replace_digest(&mut self, path: &Path, digest: String) -> Result<()> {
        self.trees.insert(path.to_owned(), digest);
        self.set_key()
    }
}

pub fn source_digest(root: &Path, path: &Path) -> Result<String> {
    let directory = checked_source(root, path)?;
    let mut hash = blake3::Hasher::new();
    for entry in walkdir::WalkDir::new(&directory)
        .follow_links(false)
        .sort_by_file_name()
        .into_iter()
        .filter_entry(|entry| {
            let name = entry.file_name().to_str();
            let conan_build_folder = entry.depth() == 1
                && entry.file_type().is_dir()
                && matches!(
                    name,
                    Some("build-debug" | "build-release" | "build-relwithdebinfo")
                );
            entry.depth() == 0
                || !(conan_build_folder
                    || matches!(name, Some(".git" | ".xmake" | "build" | "__pycache__")))
        })
    {
        let entry = entry?;
        if entry.file_type().is_file() {
            hash_field(
                &mut hash,
                entry
                    .path()
                    .strip_prefix(&directory)?
                    .as_os_str()
                    .as_encoded_bytes(),
            );
            let mut file = blake3::Hasher::new();
            file.update_reader(File::open(entry.path())?)?;
            hash_field(&mut hash, file.finalize().as_bytes());
        }
    }
    Ok(hash.finalize().to_hex().to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn editable_digest_tracks_sources_and_ignores_conan_build_outputs() -> Result<()> {
        let temporary = tempfile::tempdir()?;
        let root = dunce::canonicalize(temporary.path())?;
        let path = Path::new("vendor/library");
        let library = root.join(path);
        fs::create_dir_all(library.join("src"))?;
        fs::write(library.join("conanfile.py"), "# Test recipe\n")?;
        fs::write(library.join("src/scale.cpp"), "int scale() { return 7; }\n")?;
        let initial = source_digest(&root, path)?;

        for directory in ["build-debug", "build-release", "build-relwithdebinfo"] {
            let output = library.join(directory);
            fs::create_dir(&output)?;
            fs::write(output.join("scale.obj"), directory)?;
        }
        assert_eq!(source_digest(&root, path)?, initial);

        fs::write(library.join("src/scale.cpp"), "int scale() { return 8; }\n")?;
        assert_ne!(source_digest(&root, path)?, initial);
        Ok(())
    }
}

fn checked_source(root: &Path, path: &Path) -> Result<PathBuf> {
    if path.is_absolute()
        || path
            .components()
            .any(|part| matches!(part, std::path::Component::ParentDir))
    {
        return Err(format!(
            "expected a workspace-relative dependency source, got {}",
            path.display()
        )
        .into());
    }
    let directory = dunce::canonicalize(root.join(path))?;
    if !directory.starts_with(root)
        || directory == root
        || !directory.join("conanfile.py").is_file()
    {
        return Err(format!(
            "expected a Conan recipe inside the workspace at {}",
            path.display()
        )
        .into());
    }
    Ok(directory)
}

fn read<T: serde::de::DeserializeOwned + Default>(path: &Path) -> Result<T> {
    match fs::read(path) {
        Ok(bytes) => Ok(serde_json::from_slice(&bytes)?),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(T::default()),
        Err(error) => Err(error.into()),
    }
}

#[derive(Deserialize, Serialize)]
struct Export {
    key: String,
    cache: PathBuf,
}

#[derive(Deserialize)]
struct Reference {
    reference: String,
}

impl Conan<'_> {
    pub fn export_vendor_source(&self, relative: &Path) -> Result<String> {
        let path = checked_source(self.root, relative)?;
        let output = self.run(
            [
                OsString::from("export"),
                path.into_os_string(),
                "--lockfile=".into(),
                "--no-remote".into(),
                "--format=json".into(),
            ],
            "conan-vendor-export-",
        )?;
        let actual: Reference = serde_json::from_slice(&fs::read(output.stdout)?)?;
        Ok(actual.reference)
    }

    pub(super) fn sync_vendor(
        &self,
        name: Option<&str>,
        snapshot: &Snapshot,
    ) -> Result<Vec<String>> {
        if let Some(name) = name
            && !snapshot.vendors.contains_key(name)
        {
            return Err(format!("unknown vendor package {name:?}").into());
        }
        if snapshot.vendors.is_empty() {
            return Ok(Vec::new());
        }
        let state =
            crate::storage::workspace_directory(self.root, Path::new("build/almond/vendor"))?;
        let mut copied = Vec::new();
        for (id, row) in &snapshot.vendors {
            if name.is_some_and(|name| name != id) {
                continue;
            }
            let path = checked_source(self.root, &row.path)?;
            let record = blake3::hash(id.as_bytes()).to_hex();
            let receipt = state.join(format!("{record}.json"));
            let inputs = serde_json::to_vec(&(
                &path,
                &self.home,
                &row.reference,
                &snapshot.trees[&row.path],
            ))?;
            let key = blake3::hash(&inputs).to_hex().to_string();
            if read::<Option<Export>>(&receipt)
                .unwrap_or_default()
                .is_some_and(|record| {
                    record.key == key && record.cache.join("conanfile.py").is_file()
                })
            {
                continue;
            }
            let actual = self.export_vendor_source(&row.path)?;
            if actual != row.reference {
                return Err(format!("vendor package {id:?} exported {actual}, expected {}; review the new vendor reference before replacing the lock", row.reference).into());
            }
            let output = self.run(
                ["cache", "path", row.reference.as_str()],
                "conan-vendor-path-",
            )?;
            let cache = PathBuf::from(fs::read_to_string(output.stdout)?.trim());
            crate::storage::write_if_changed(
                &receipt,
                &serde_json::to_vec(&Some(Export { key, cache }))?,
            )?;
            copied.push(row.reference.clone());
        }
        Ok(copied)
    }

    pub fn vendor(&self, action: Vendor) -> Result<Value> {
        let snapshot = snapshot(self.root)?;
        match action {
            Vendor::List => Ok(serde_json::to_value(snapshot.vendors)?),
            Vendor::Sync { name } => {
                Ok(json!({"exported": self.sync_vendor(name.as_deref(), &snapshot)?}))
            }
            Vendor::Add(_) | Vendor::Update(_) => {
                unreachable!("vendor edits use dependency review")
            }
        }
    }

    pub fn editable(&self, action: Editable) -> Result<Value> {
        let mapping = editable::mapping(self.root)?;
        let selection = match &action {
            Editable::Sync(selection)
            | Editable::Enable(selection)
            | Editable::Disable(selection) => selection.name.as_deref(),
            Editable::Status { .. } => None,
            Editable::Add(_) | Editable::Update(_) => {
                unreachable!("editable edits use dependency review")
            }
        };
        let selected = mapping
            .iter()
            .filter(|(reference, _)| {
                selection.is_none_or(|name| {
                    *reference == name
                        || reference
                            .split_once('/')
                            .is_some_and(|(package, _)| name == package)
                })
            })
            .collect::<Vec<_>>();
        if selection.is_some() && selected.len() != 1 {
            return Err("choose one declared editable reference or package name".into());
        }
        let mut rows = Vec::new();
        let registrations = self.editable_registrations()?;
        for (reference, relative) in selected {
            if reference.contains(['*', '?', '[', ']', '#']) {
                return Err(
                    format!("editable {reference:?} needs an exact recipe reference").into(),
                );
            }
            let directory = self.root.join(relative);
            let revision = gitlink(self.root, relative, self.cancellation)?;
            if matches!(&action, Editable::Sync(_) | Editable::Enable(_)) {
                self.sync_editable(relative, &revision, action.offline())?;
            }
            let head = checkout_head(&directory, self.cancellation)?;
            let active = registrations.get(reference);
            if matches!(&action, Editable::Enable(_) | Editable::Disable(_))
                && let Some(record) = active
            {
                let path = record
                    .get("path")
                    .and_then(Value::as_str)
                    .ok_or("invalid Conan editable registration")?;
                if dunce::canonicalize(path)?
                    != checked_source(self.root, relative)?.join("conanfile.py")
                {
                    return Err(
                        format!("editable {reference:?} belongs to another workspace").into(),
                    );
                }
            }
            if matches!(&action, Editable::Enable(_)) {
                let directory = checked_source(self.root, relative)?;
                if head.as_deref() != Some(&revision) {
                    return Err(format!(
                        "editable {reference:?} must be checked out at {revision}"
                    )
                    .into());
                }
                if active.is_none() {
                    self.register_editable(reference, &directory)?;
                }
            } else if matches!(&action, Editable::Disable(_)) && active.is_some() {
                self.run(
                    ["editable", "remove", "--refs", reference.as_str()],
                    "conan-editable-remove-",
                )?;
            }
            rows.push(json!({"reference": reference, "path": directory, "pinned": revision, "head": head,
                             "registered": match &action { Editable::Enable(_) => true, Editable::Disable(_) => false, _ => active.is_some() }}));
        }
        Ok(json!({"editables": rows}))
    }

    fn editable_registrations(&self) -> Result<BTreeMap<String, Value>> {
        let output = self.run(
            ["editable", "list", "--format=json"],
            "conan-editable-list-",
        )?;
        Ok(serde_json::from_slice(&fs::read(output.stdout)?)?)
    }

    fn register_editable(&self, reference: &str, directory: &Path) -> Result<()> {
        self.run(
            [
                OsString::from("editable"),
                "add".into(),
                directory.as_os_str().into(),
                "--ref".into(),
                reference.into(),
                "--no-remote".into(),
            ],
            "conan-editable-add-",
        )?;
        Ok(())
    }

    fn sync_editable(&self, relative: &Path, revision: &str, offline: bool) -> Result<()> {
        let directory = self.root.join(relative);
        if let Some(head) = checkout_head(&directory, self.cancellation)?
            && head != revision
            && !git(
                &directory,
                ["status".into(), "--porcelain".into()],
                self.cancellation,
            )?
            .is_empty()
        {
            return Err(format!(
                "submodule {} has local changes at {head}; expected {revision}",
                relative.display()
            )
            .into());
        }
        git_command(
            self.root,
            [
                "submodule".into(),
                "update".into(),
                "--checkout".into(),
                "--init".into(),
                "--recursive".into(),
                "--".into(),
                relative.as_os_str().into(),
            ],
            offline,
            self.cancellation,
        )?;
        Ok(())
    }
}

pub fn gitlink(root: &Path, relative: &Path, cancellation: &Cancellation) -> Result<String> {
    submodule_path(root, relative)?;
    let pinned = git(
        root,
        [
            OsString::from("ls-files"),
            "--stage".into(),
            "--".into(),
            relative.as_os_str().into(),
        ],
        cancellation,
    )?;
    let mut fields = pinned.split_whitespace();
    match (fields.next(), fields.next(), fields.next()) {
        (Some("160000"), Some(revision), Some("0")) => Ok(revision.to_owned()),
        _ => Err(format!("expected a pinned Git submodule at {}", relative.display()).into()),
    }
}

fn submodule_path(root: &Path, relative: &Path) -> Result<PathBuf> {
    if relative.as_os_str().is_empty()
        || relative
            .components()
            .any(|part| !matches!(part, std::path::Component::Normal(_)))
    {
        return Err(format!(
            "expected a workspace-relative submodule path, got {}",
            relative.display()
        )
        .into());
    }
    if let Some(existing) = root.join(relative).ancestors().find(|path| path.exists())
        && !dunce::canonicalize(existing)?.starts_with(root)
    {
        return Err(format!(
            "submodule path leaves the workspace: {}",
            relative.display()
        )
        .into());
    }
    Ok(root.join(relative))
}

fn checkout_head(directory: &Path, cancellation: &Cancellation) -> Result<Option<String>> {
    if !directory.join(".git").exists() {
        return Ok(None);
    }
    let head = git(directory, ["rev-parse".into(), "HEAD".into()], cancellation)?;
    Ok(Some(head.trim().to_owned()))
}

fn git(
    root: &Path,
    arguments: impl IntoIterator<Item = OsString>,
    cancellation: &Cancellation,
) -> Result<String> {
    git_command(root, arguments, false, cancellation)
}

fn git_command(
    root: &Path,
    arguments: impl IntoIterator<Item = OsString>,
    offline: bool,
    cancellation: &Cancellation,
) -> Result<String> {
    let executable = process::find_executable(std::ffi::OsStr::new("git"), root)?;
    let logs = tempfile::tempdir()?;
    let command = CommandSpec {
        executable,
        args: arguments.into_iter().collect(),
        directory: root.to_owned(),
        environment: if offline {
            BTreeMap::from([("GIT_ALLOW_PROTOCOL".into(), Some("file".into()))])
        } else {
            BTreeMap::new()
        },
        timeout: Duration::from_secs(120),
    };
    let output = command.run(logs.path(), "git-", cancellation)?;
    if !output.success {
        let mut message = String::new();
        use std::io::Read as _;
        File::open(output.stderr)?
            .take(8192)
            .read_to_string(&mut message)?;
        return Err(format!("git exited with {:?}: {}", output.exit_code, message.trim()).into());
    }
    Ok(fs::read_to_string(output.stdout)?)
}
