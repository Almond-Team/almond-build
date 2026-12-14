use super::{Result, request_id, sln};
use crate::storage;
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

pub(super) struct Baseline {
    pub path: PathBuf,
    snapshot: PathBuf,
    current: Option<String>,
    previous: String,
    digest: Option<String>,
    migrated: bool,
}

fn conflict(path: &Path, why: impl std::fmt::Display) -> String {
    format!(
        "solution conflict at {}: {why}. Keep this file and compare with 'almond ide generate rider --solution-dir build/compare' in a separate directory.",
        path.display()
    )
}

impl Baseline {
    pub fn load(root: &Path, inventory: &Path, path: &Path, updating: bool) -> Result<Self> {
        let relative = path.strip_prefix(root)?;
        let request = request_id(relative)?;
        let directory = inventory.parent().ok_or("missing IDE output directory")?;
        let snapshot = directory
            .join("snapshots/v1")
            .join(format!("{request}.sln"));
        let mut baseline = Self {
            path: path.to_owned(),
            snapshot,
            current: None,
            previous: String::new(),
            digest: None,
            migrated: false,
        };
        let Some(digest) = storage::current_hash(path)? else {
            if updating {
                return Err(format!(
                    "missing solution {}. Use 'almond ide generate' to create it explicitly.",
                    path.display()
                )
                .into());
            }
            return Ok(baseline);
        };
        let expected = storage::recorded_hash(root, inventory, path)?
            .ok_or_else(|| conflict(path, "no matching inventory entry"))?;
        let old = blake3::hash(relative.as_os_str().as_encoded_bytes()).to_hex();
        let mut owned = false;
        for file in [
            root.join("build/rider/almond/requests")
                .join(format!("{request}.json")),
            directory.join("requests").join(format!("{old}.json")),
        ] {
            if let Some(actual) = storage::current_hash(&file)? {
                owned = storage::recorded_hash(root, inventory, &file)? == Some(actual);
                break;
            }
        }
        if !owned {
            return Err(conflict(path, format!("cannot verify saved request {request}")).into());
        }
        let current = fs::read_to_string(path).map_err(|why| conflict(path, why))?;
        if blake3::hash(current.as_bytes()).to_hex().as_str() != digest {
            return Err(format!("{} changed during read. Retry refresh.", path.display()).into());
        }
        baseline.previous = match storage::recorded_hash(root, inventory, &baseline.snapshot)? {
            Some(hash) => {
                let saved = fs::read_to_string(&baseline.snapshot)
                    .map_err(|why| conflict(path, format!("snapshot {request}: {why}")))?;
                if blake3::hash(saved.as_bytes()).to_hex().as_str() != hash {
                    return Err(conflict(path, format!("damaged snapshot {request}")).into());
                }
                sln::validate(&current).map_err(|why| conflict(path, why))?;
                saved
            }
            None => {
                baseline.migrated = true;
                sln::legacy(&current, &expected).map_err(|why| conflict(path, why))?
            }
        };
        baseline.current = Some(current);
        baseline.digest = Some(digest);
        Ok(baseline)
    }

    pub fn verify_current(&self) -> Result<()> {
        if storage::current_hash(&self.path)? != self.digest {
            return Err(format!(
                "{} changed while verifying the export. Retry refresh.",
                self.path.display()
            )
            .into());
        }
        Ok(())
    }

    pub fn reusable(&self) -> bool {
        !self.migrated
            && self.current.as_deref().is_some_and(|current| {
                sln::merge(&self.previous, current, &self.previous)
                    .is_ok_and(|merged| merged == current)
            })
    }

    pub fn stage(
        self,
        root: &Path,
        desired: String,
        outputs: &mut BTreeMap<PathBuf, Vec<u8>>,
        reviewed: &mut BTreeMap<PathBuf, Option<String>>,
    ) -> Result<()> {
        let merged = match self.current {
            Some(current) => sln::merge(&self.previous, &current, &desired)
                .map_err(|why| conflict(&self.path, why))?,
            None => {
                sln::validate(&desired).map_err(|why| conflict(&self.path, why))?;
                desired.clone()
            }
        };
        reviewed.insert(self.path.strip_prefix(root)?.to_owned(), self.digest);
        outputs.insert(self.snapshot, desired.into_bytes());
        outputs.insert(self.path, merged.into_bytes());
        Ok(())
    }
}
