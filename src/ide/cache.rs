use super::{Generate, Report, Result, Timing};
use crate::model::{Backend, ProjectSpec};
use crate::settings::Tool;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Deserialize, Serialize)]
struct Receipt<T> {
    key: String,
    outputs: BTreeMap<PathBuf, String>,
    report: T,
}

pub(super) fn key(
    root: &Path,
    project: &ProjectSpec,
    options: &Generate,
    profiles: &[&str],
    toolchain: Option<&str>,
    vc_targets: Option<blake3::Hash>,
) -> Result<Option<String>> {
    if project.native
        || !root.join("conan.lock").is_file()
        || project.backend == Backend::Bazel && !root.join("MODULE.bazel.lock").is_file()
    {
        return Ok(None);
    }
    let mut hash = blake3::Hasher::new();
    let mut add = |bytes: &[u8]| {
        hash.update(&(bytes.len() as u64).to_le_bytes());
        hash.update(bytes);
    };
    add(&serde_json::to_vec(options)?);
    add(toolchain.unwrap_or_default().as_bytes());
    if let Some(fingerprint) = vc_targets {
        add(fingerprint.as_bytes());
    }
    let executable = std::env::current_exe()?;
    add(executable.as_os_str().as_encoded_bytes());
    add(blake3::hash(&fs::read(&executable)?).as_bytes());
    add(super::watch::fingerprint(root, project, options, true)?.as_bytes());
    let tool = match project.backend {
        Backend::Xmake => Tool::Xmake,
        Backend::Bazel => Tool::Bazel,
    };
    let tool = project
        .settings
        .tool(tool, root)
        .expect("backend default")
        .value;
    let tool = crate::process::find_executable(tool.as_os_str(), root)?;
    if let Some(var) = std::env::var_os("ALMOND_BAZEL_OUTPUT_ROOT") {
        add(var.as_encoded_bytes());
    }
    for &name in profiles {
        let stage = crate::build::stage_for(root, project, name)?;
        let resolved = project.resolve(Some(name), project.backend, &BTreeMap::new())?;
        let key = match project.backend {
            Backend::Xmake => crate::managed::input_key(root, project, &resolved, &tool)?,
            Backend::Bazel => crate::bazel::managed::check_key(root, project, &resolved, &tool)?
                .expect("active Bzlmod lock"),
        };
        if fs::read_to_string(crate::managed::stamp(&stage))
            .ok()
            .as_ref()
            != Some(&key)
        {
            return Ok(None);
        }
        let inventory =
            crate::storage::inspect_inventory(root, &stage.join("managed-inventory.json"))?;
        if inventory.pending || !inventory.missing.is_empty() || !inventory.edited.is_empty() {
            return Ok(None);
        }
        if project.backend == Backend::Xmake && options.database.is_some() {
            for target in resolved.targets.values() {
                let (files, _) = crate::project_files::collect_files(root, target)?;
                for file in files.keys().filter(|file| root.join(file).is_file()) {
                    add(blake3::hash(&fs::read(root.join(file))?).as_bytes());
                }
            }
        }
        add(key.as_bytes());
    }
    Ok(Some(hash.finalize().to_hex().to_string()))
}

pub(super) fn load(
    root: &Path,
    path: &Path,
    key: &str,
    baseline: Option<&super::baseline::Baseline>,
) -> Result<Option<Report>> {
    let Some(mut receipt) = fs::read(path)
        .ok()
        .and_then(|bytes| serde_json::from_slice::<Receipt<Report>>(&bytes).ok())
    else {
        return Ok(None);
    };
    if receipt.key != key
        || receipt.outputs.is_empty()
        || receipt.report.profiles.values().any(|row| !row.reusable())
    {
        return Ok(None);
    }
    if let Some(base) = baseline
        && (!base.reusable() || base.path != receipt.report.solution)
    {
        return Ok(None);
    }
    for (path, hash) in &receipt.outputs {
        if baseline.is_some_and(|base| base.path == *path) {
            continue;
        }
        if !path.starts_with(root) || crate::storage::current_hash(path)?.as_ref() != Some(hash) {
            return Ok(None);
        }
    }
    if let Some(base) = baseline {
        base.verify_current()?;
    }
    for row in receipt.report.profiles.values_mut() {
        row.mark_reused();
    }
    receipt.report.changed_outputs = 0;
    receipt.report.cache = "inputs-match".into();
    receipt.report.timing_ms = Timing {
        files: 0,
        metadata: 0,
        render_and_publish: 0,
    };
    Ok(Some(receipt.report))
}

pub(super) fn outputs(values: &BTreeMap<PathBuf, Vec<u8>>) -> BTreeMap<PathBuf, String> {
    values
        .iter()
        .map(|(path, bytes)| (path.clone(), blake3::hash(bytes).to_hex().to_string()))
        .collect()
}

pub(super) fn save(
    path: &Path,
    key: String,
    outputs: BTreeMap<PathBuf, String>,
    report: &Report,
) -> Result<()> {
    crate::storage::write_if_changed(
        path,
        &serde_json::to_vec(&Receipt {
            key,
            outputs,
            report,
        })?,
    )?;
    Ok(())
}
