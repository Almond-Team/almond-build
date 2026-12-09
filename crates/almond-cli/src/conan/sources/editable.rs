use super::{
    Conan, Result, checked_source, checkout_head, git, git_command, gitlink, read, submodule_path,
};
use crate::process::Cancellation;
use clap::Args;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::ffi::OsString;
use std::path::{Path, PathBuf};

pub const MANIFEST: &str = "almond-editables.json";

#[derive(Args)]
pub struct Add {
    pub url: OsString,
    #[arg(long = "conan-ref")]
    pub reference: String,
    #[arg(long)]
    pub path: Option<PathBuf>,
    #[arg(long = "bind", value_name = "TARGET=COMPONENT[:public|private]")]
    pub bindings: Vec<String>,
    #[arg(long = "option", value_name = "NAME=VALUE")]
    pub options: Vec<String>,
    #[arg(long)]
    pub offline: bool,
}

#[derive(Args)]
pub struct Update {
    pub name: String,
    #[arg(long)]
    pub commit: String,
    #[arg(long, help = "Preview for later application with deps lock apply")]
    pub preview: bool,
    #[arg(long)]
    pub offline: bool,
}

#[derive(Serialize, Deserialize)]
pub struct Revision {
    pub path: PathBuf,
    pub previous: String,
    pub next: String,
}

impl Revision {
    pub fn checkout(&self, root: &Path, cancellation: &Cancellation) -> Result<()> {
        let directory = submodule_path(root, &self.path)?;
        let pinned = gitlink(root, &self.path, cancellation)?;
        let head = checkout_head(&directory, cancellation)?;
        let dirty = !git(
            &directory,
            ["status".into(), "--porcelain".into()],
            cancellation,
        )?
        .is_empty();
        if dirty
            || ![&self.previous, &self.next].contains(&&pinned)
            || ![Some(self.previous.as_str()), Some(self.next.as_str())].contains(&head.as_deref())
        {
            return Err(format!("editable {} changed since preview", self.path.display()).into());
        }
        if head.as_deref() != Some(&self.next) {
            git(
                &directory,
                [
                    "checkout".into(),
                    "--detach".into(),
                    self.next.as_str().into(),
                ],
                cancellation,
            )?;
        }
        if pinned != self.next {
            let path = self
                .path
                .to_str()
                .ok_or("editable Git path must be UTF-8")?
                .replace('\\', "/");
            let entry = format!("160000,{},{}", self.next, path);
            git(
                root,
                ["update-index".into(), "--cacheinfo".into(), entry.into()],
                cancellation,
            )?;
        }
        Ok(())
    }
}

pub fn mapping(root: &Path) -> Result<BTreeMap<String, PathBuf>> {
    read(&root.join(MANIFEST))
}

pub fn select<'a>(
    mapping: &'a BTreeMap<String, PathBuf>,
    name: &str,
) -> Result<(&'a str, &'a Path)> {
    let mut entries = mapping.iter().filter(|(reference, _)| {
        *reference == name
            || reference
                .split_once('/')
                .is_some_and(|(package, _)| package == name)
    });
    let (reference, path) = entries.next().ok_or("unknown editable package")?;
    if entries.next().is_some() {
        return Err("select an exact editable reference".into());
    }
    Ok((reference, path))
}

pub fn prepare_add(
    root: &Path,
    path: &Path,
    options: &Add,
    cancel: &Cancellation,
) -> Result<String> {
    let base = git(root, ["rev-parse".into(), "--show-toplevel".into()], cancel)?;
    if dunce::canonicalize(base.trim())? != root {
        return Err("the Almond workspace must be the Git checkout root".into());
    }
    if options.reference.contains(['*', '?', '[', ']', '#'])
        || options.reference.split_once('/').is_none()
    {
        return Err("choose an exact Conan reference without a recipe revision".into());
    }
    let directory = submodule_path(root, path)?;
    let git_path = path
        .to_str()
        .ok_or("editable Git path must be UTF-8")?
        .replace('\\', "/");
    if directory.exists() {
        gitlink(root, path, cancel)?;
        let rows = git(
            root,
            [
                "config".into(),
                "--file".into(),
                ".gitmodules".into(),
                "--get-regexp".into(),
                "^submodule\\..*\\.path$".into(),
            ],
            cancel,
        )?;
        let mut keys = rows
            .lines()
            .filter_map(|row| row.split_once(' '))
            .filter_map(|(key, value)| {
                (value == git_path)
                    .then(|| key.strip_suffix(".path"))
                    .flatten()
            });
        let key = keys
            .next()
            .ok_or("the existing submodule has no .gitmodules entry")?;
        if keys.next().is_some() {
            return Err("the existing submodule path is ambiguous".into());
        }
        let url = git(
            root,
            [
                "config".into(),
                "--file".into(),
                ".gitmodules".into(),
                "--get".into(),
                format!("{key}.url").into(),
            ],
            cancel,
        )?;
        if url.trim() != options.url {
            return Err("the existing submodule URL differs from the requested URL".into());
        }
    } else {
        git_command(
            root,
            [
                "submodule".into(),
                "add".into(),
                "--".into(),
                options.url.clone(),
                git_path.into(),
            ],
            options.offline,
            cancel,
        )?;
    }
    let pinned = gitlink(root, path, cancel)?;
    if checkout_head(&directory, cancel)?.as_deref() != Some(&pinned)
        || !git(&directory, ["status".into(), "--porcelain".into()], cancel)?.is_empty()
    {
        return Err(format!(
            "expected a clean editable checkout at {pinned}: {}",
            path.display()
        )
        .into());
    }
    Ok(pinned)
}

pub fn resolve_revision(
    root: &Path,
    path: &Path,
    update: &Update,
    cancel: &Cancellation,
) -> Result<Revision> {
    let directory = checked_source(root, path)?;
    let pinned = gitlink(root, path, cancel)?;
    if checkout_head(&directory, cancel)?.as_deref() != Some(&pinned)
        || !git(&directory, ["status".into(), "--porcelain".into()], cancel)?.is_empty()
    {
        return Err(format!(
            "expected a clean editable checkout at {pinned}: {}",
            path.display()
        )
        .into());
    }
    if !(7..=64).contains(&update.commit.len())
        || !update.commit.bytes().all(|byte| byte.is_ascii_hexdigit())
    {
        return Err("--commit expects a Git commit SHA".into());
    }
    let verify = || {
        git(
            &directory,
            [
                "rev-parse".into(),
                "--verify".into(),
                format!("{}^{{commit}}", update.commit).into(),
            ],
            cancel,
        )
    };
    let revision = match verify() {
        Err(_) if !update.offline => {
            git(
                &directory,
                [
                    "fetch".into(),
                    "origin".into(),
                    update.commit.as_str().into(),
                ],
                cancel,
            )?;
            verify()?
        }
        result => result?,
    };
    Ok(Revision {
        path: path.to_owned(),
        previous: pinned,
        next: revision.trim().into(),
    })
}

pub fn export_revision(conan: &Conan<'_>, revision: &Revision) -> Result<(String, String)> {
    let directory = checked_source(conan.root, &revision.path)?;
    let temporary = tempfile::Builder::new()
        .prefix("editable-")
        .tempdir_in(conan.stage)?;
    let copy = temporary.path().join("source");
    git(
        conan.root,
        [
            "clone".into(),
            "--quiet".into(),
            "--shared".into(),
            "--no-checkout".into(),
            "--".into(),
            directory.into_os_string(),
            copy.as_os_str().into(),
        ],
        conan.cancellation,
    )?;
    git(
        &copy,
        [
            "checkout".into(),
            "--quiet".into(),
            "--detach".into(),
            revision.next.as_str().into(),
        ],
        conan.cancellation,
    )?;
    let relative = copy.strip_prefix(conan.root)?;
    Ok((
        conan.export_vendor_source(relative)?,
        super::source_digest(conan.root, relative)?,
    ))
}

pub fn review_without_registration<T>(
    conan: &Conan<'_>,
    reference: &str,
    path: &Path,
    review: impl FnOnce() -> Result<T>,
) -> Result<T> {
    let registrations = conan.editable_registrations()?;
    let Some(active) = registrations.get(reference) else {
        return review();
    };
    let directory = checked_source(conan.root, path)?;
    let registered = active["path"]
        .as_str()
        .ok_or("invalid Conan editable registration")?;
    if dunce::canonicalize(registered)? != directory.join("conanfile.py") {
        return Err(format!("editable {reference:?} belongs to another workspace").into());
    }
    conan.run(
        ["editable", "remove", "--refs", reference],
        "conan-editable-review-",
    )?;
    let result = review();
    let reset = Cancellation::default();
    let restoration = Conan {
        root: conan.root,
        stage: conan.stage,
        executable: conan.executable.clone(),
        home: conan.home.clone(),
        offline: conan.offline,
        remote: conan.remote.clone(),
        cancellation: &reset,
    };
    restoration.register_editable(reference, &directory)?;
    result
}
