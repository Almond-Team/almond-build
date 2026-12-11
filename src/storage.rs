use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::io::{self, Write};
use std::path::{Component, Path, PathBuf};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Default, Deserialize, Serialize)]
struct Inventory {
    files: BTreeMap<PathBuf, String>,
}

#[derive(Deserialize, Serialize)]
struct Pending {
    stage: String,
    inventory: Inventory,
    changes: Vec<Change>,
}

#[derive(Deserialize, Serialize)]
struct Change {
    path: PathBuf,
    before: Option<String>,
}

pub fn write_if_changed(path: &Path, contents: &[u8]) -> io::Result<()> {
    match fs::read(path) {
        Ok(old) if old == contents => return Ok(()),
        Ok(_) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error),
    }
    let parent = path
        .parent()
        .ok_or_else(|| io::Error::other("output has no parent directory"))?;
    fs::create_dir_all(parent)?;
    let mut candidate = tempfile::NamedTempFile::new_in(parent)?;
    candidate.write_all(contents)?;
    candidate.as_file().sync_all()?;
    candidate.persist(path)?;
    Ok(())
}

/// Call with the workspace lock held.
pub fn publish(
    root: &Path,
    inventory_path: &Path,
    outputs: BTreeMap<PathBuf, Vec<u8>>,
) -> Result<usize> {
    publish_with_baseline(root, inventory_path, outputs, &BTreeMap::new())
}

/// Publish user-reviewed edits only over the exact files the review inspected.
pub fn publish_with_baseline(
    root: &Path,
    inventory_path: &Path,
    outputs: BTreeMap<PathBuf, Vec<u8>>,
    reviewed: &BTreeMap<PathBuf, Option<String>>,
) -> Result<usize> {
    recover(root, inventory_path)?;
    let journal = inventory_path.with_extension("pending.json");
    let mut inventory = read_inventory(inventory_path)?;
    let mut contents = Vec::new();
    let mut changes = Vec::new();
    for (path, new) in &outputs {
        let relative = path.strip_prefix(root)?;
        let destination = output_path(root, relative)?;
        let before = current_hash(&destination)?;
        let after = hash(new);
        if before.as_ref() == Some(&after) {
            continue;
        }
        if let Some(expected) = reviewed.get(relative) {
            if expected != &before {
                return Err(format!("reviewed file changed: {}", path.display()).into());
            }
        } else if before.is_some() && inventory.files.get(relative) != before.as_ref() {
            return Err(format!("output contains unowned changes: {}", path.display()).into());
        }
        inventory.files.insert(relative.to_owned(), after);
        changes.push(Change {
            path: relative.to_owned(),
            before,
        });
        contents.push(new);
    }
    let count = changes.len();
    if count == 0 {
        return Ok(0);
    }
    let directory = workspace_directory(
        root,
        inventory_path.parent().ok_or("inventory has no parent")?,
    )?;
    let stage = tempfile::Builder::new()
        .prefix("publish-")
        .tempdir_in(directory)?;
    for (index, bytes) in contents.into_iter().enumerate() {
        write_if_changed(&stage.path().join(index.to_string()), bytes)?;
    }
    let pending = Pending {
        stage: stage
            .path()
            .file_name()
            .and_then(|name| name.to_str())
            .ok_or("invalid staging name")?
            .to_owned(),
        inventory,
        changes,
    };
    write_if_changed(&journal, &serde_json::to_vec(&pending)?)?;
    let _retained_stage = stage.keep();
    finish(root, inventory_path, &journal, pending)?;
    Ok(count)
}

pub fn recover(root: &Path, inventory_path: &Path) -> Result<()> {
    let journal = inventory_path.with_extension("pending.json");
    match fs::read(&journal) {
        Ok(bytes) => finish(
            root,
            inventory_path,
            &journal,
            serde_json::from_slice(&bytes)?,
        ),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
    }
}

fn read_inventory(path: &Path) -> Result<Inventory> {
    match fs::read(path) {
        Ok(bytes) => Ok(serde_json::from_slice(&bytes)?),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(Inventory::default()),
        Err(error) => Err(error.into()),
    }
}

#[derive(Serialize)]
pub struct Inspection {
    pub pending: bool,
    pub missing: Vec<PathBuf>,
    pub edited: Vec<PathBuf>,
}

pub fn inspect_inventory(root: &Path, path: &Path) -> Result<Inspection> {
    let mut report = Inspection {
        pending: path.with_extension("pending.json").try_exists()?,
        missing: Vec::new(),
        edited: Vec::new(),
    };
    let inventory = read_inventory(path)?;
    for (relative, expected) in &inventory.files {
        if relative.as_os_str().is_empty()
            || !relative
                .components()
                .all(|part| matches!(part, Component::Normal(_)))
        {
            return Err(format!("invalid inventory path {}", relative.display()).into());
        }
        let destination = root.join(relative);
        match current_hash(&destination)? {
            Some(actual) if &actual == expected => {}
            Some(_) => report.edited.push(destination),
            None => report.missing.push(destination),
        }
    }
    if inventory.files.is_empty() {
        report.missing.push(path.to_owned());
    }
    Ok(report)
}

pub fn preflight(
    root: &Path,
    inventory_path: &Path,
    outputs: &BTreeMap<PathBuf, Vec<u8>>,
) -> Result<()> {
    let inventory = read_inventory(inventory_path)?;
    for (path, new) in outputs {
        let relative = path.strip_prefix(root)?;
        let current = current_hash(path)?;
        if let Some(current) = current
            && current != hash(new)
            && inventory.files.get(relative) != Some(&current)
        {
            return Err(format!("output contains unowned changes: {}", path.display()).into());
        }
    }
    Ok(())
}

fn finish(root: &Path, inventory_path: &Path, journal: &Path, pending: Pending) -> Result<()> {
    let valid_stage = pending
        .stage
        .strip_prefix("publish-")
        .is_some_and(|suffix| {
            !suffix.is_empty() && suffix.bytes().all(|byte| byte.is_ascii_alphanumeric())
        });
    if !valid_stage {
        return Err("invalid publication staging directory".into());
    }
    let stage = inventory_path
        .parent()
        .ok_or("inventory has no parent")?
        .join(&pending.stage);
    if !fs::symlink_metadata(&stage)?.file_type().is_dir() || dunce::canonicalize(&stage)? != stage
    {
        return Err("publication staging directory has moved".into());
    }
    let mut writes = Vec::new();
    for (index, change) in pending.changes.into_iter().enumerate() {
        let destination = output_path(root, &change.path)?;
        let after = pending
            .inventory
            .files
            .get(&change.path)
            .ok_or("missing output digest")?;
        let current = current_hash(&destination)?;
        if current.as_ref() == Some(after) {
            continue;
        }
        if current != change.before {
            return Err(format!(
                "publication was interrupted and {} changed outside Almond",
                destination.display()
            )
            .into());
        }
        let staged = stage.join(index.to_string());
        if current_hash(&staged)?.as_ref() != Some(after) {
            return Err(format!("damaged staged output for {}", destination.display()).into());
        }
        writes.push((destination, staged));
    }
    for (destination, staged) in writes {
        write_if_changed(&destination, &fs::read(staged)?)?;
    }
    write_if_changed(
        inventory_path,
        &serde_json::to_vec_pretty(&pending.inventory)?,
    )?;
    fs::remove_file(journal)?;
    for entry in fs::read_dir(&stage)? {
        fs::remove_file(entry?.path())?;
    }
    fs::remove_dir(stage)?;
    Ok(())
}

fn output_path(root: &Path, relative: &Path) -> Result<PathBuf> {
    if relative.as_os_str().is_empty()
        || !relative
            .components()
            .all(|part| matches!(part, Component::Normal(_)))
    {
        return Err(format!("invalid output path {}", relative.display()).into());
    }
    let parent = workspace_directory(root, relative.parent().ok_or("output has no parent")?)?;
    Ok(parent.join(relative.file_name().ok_or("output has no file name")?))
}

pub fn current_hash(path: &Path) -> Result<Option<String>> {
    match fs::symlink_metadata(path) {
        Ok(metadata) if metadata.file_type().is_file() => Ok(Some(hash(&fs::read(path)?))),
        Ok(_) => Err(format!("output is not a regular file: {}", path.display()).into()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
    }
}

fn hash(bytes: &[u8]) -> String {
    blake3::hash(bytes).to_hex().to_string()
}

pub fn workspace_directory(root: &Path, requested: &Path) -> Result<PathBuf> {
    if requested
        .components()
        .any(|component| component == Component::ParentDir)
    {
        return Err(format!(
            "workspace output uses a parent traversal: {}",
            requested.display()
        )
        .into());
    }
    let path = root.join(requested);
    let existing = path
        .ancestors()
        .find(|ancestor| ancestor.exists())
        .ok_or("output has no existing parent")?;
    let resolved = dunce::canonicalize(existing)?.join(path.strip_prefix(existing)?);
    if !resolved.starts_with(root) {
        return Err(format!("output leaves the workspace: {}", path.display()).into());
    }
    fs::create_dir_all(&resolved)?;
    Ok(resolved)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn publication_resumes_after_partial_replacement() -> Result<()> {
        let fixture = tempfile::tempdir()?;
        let root = dunce::canonicalize(fixture.path())?;
        let first = root.join("first");
        let second = root.join("second");
        let inventory = root.join("inventory.json");
        let journal = inventory.with_extension("pending.json");
        let stage = root.join("publish-exercise");
        fs::create_dir(&stage)?;
        fs::write(&first, b"new first")?;
        fs::write(&second, b"old second")?;
        fs::write(stage.join("0"), b"new first")?;
        fs::write(stage.join("1"), b"new second")?;
        let pending = Pending {
            stage: "publish-exercise".into(),
            inventory: Inventory {
                files: BTreeMap::from([
                    ("first".into(), hash(b"new first")),
                    ("second".into(), hash(b"new second")),
                ]),
            },
            changes: vec![
                Change {
                    path: "first".into(),
                    before: Some(hash(b"old first")),
                },
                Change {
                    path: "second".into(),
                    before: Some(hash(b"old second")),
                },
            ],
        };
        fs::write(&journal, serde_json::to_vec(&pending)?)?;
        fs::write(&second, b"user edited")?;
        let error = publish(&root, &inventory, BTreeMap::new()).unwrap_err();
        assert!(error.to_string().contains("changed outside Almond"));
        assert_eq!(fs::read(&second)?, b"user edited");
        assert!(journal.exists());
        fs::write(&second, b"old second")?;
        publish(&root, &inventory, BTreeMap::new())?;
        assert_eq!(fs::read(&first)?, b"new first");
        assert_eq!(fs::read(&second)?, b"new second");
        assert!(!journal.exists());
        assert!(!stage.exists());
        Ok(())
    }

    #[test]
    fn conflict_leaves_every_other_output_in_place() -> Result<()> {
        let fixture = tempfile::tempdir()?;
        let root = dunce::canonicalize(fixture.path())?;
        let owned = root.join("a-owned");
        let external = root.join("b-external");
        let inventory = root.join("inventory.json");
        publish(
            &root,
            &inventory,
            BTreeMap::from([(owned.clone(), b"old".to_vec())]),
        )?;
        fs::write(&external, b"user data")?;
        let content = BTreeMap::from([
            (owned.clone(), b"new".to_vec()),
            (external.clone(), b"new".to_vec()),
        ]);
        assert!(publish(&root, &inventory, content).is_err());
        assert_eq!(fs::read(&owned)?, b"old");
        assert_eq!(fs::read(&external)?, b"user data");
        Ok(())
    }
}
