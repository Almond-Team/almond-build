use super::{Conan, Receipt, Result, profile_arguments, recipe_reference, storage};
use crate::release::sha256;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsString;
use std::fs;
use std::path::{Component, Path, PathBuf};

#[derive(Clone, Debug, Eq, PartialEq, Deserialize, Serialize)]
struct Binary {
    reference: String,
    context: String,
    settings: Value,
    options: Value,
}

#[derive(Deserialize, Serialize)]
struct Manifest {
    reference: String,
    binaries: BTreeMap<String, Binary>,
    files: BTreeMap<PathBuf, String>,
}

struct Record {
    receipt: Receipt,
    graph: Value,
    binaries: BTreeMap<String, Binary>,
}

impl Record {
    fn read(directory: &Path) -> Result<Self> {
        let receipt = serde_json::from_slice(&fs::read(directory.join("package.json"))?)?;
        let graph = serde_json::from_slice(&fs::read(directory.join("graph.json"))?)?;
        let binaries = binaries(&graph)?;
        Ok(Self {
            receipt,
            graph,
            binaries,
        })
    }

    fn sbom(&self) -> Result<Value> {
        let nodes = self.graph["graph"]["nodes"]
            .as_object()
            .ok_or("missing Conan graph nodes")?;
        let mut components = BTreeMap::new();
        let mut relations = Vec::new();
        let mut root = None;
        for (id, binary) in &self.binaries {
            let node = &nodes[id];
            let identity = identity(binary);
            let name = node["name"].as_str().ok_or("missing Conan package name")?;
            let mut component = json!({
                "type": node["package_type"].as_str().filter(|kind| *kind == "application").unwrap_or("library"),
                "name": name, "version": node["version"], "bom-ref": identity,
                "properties": [
                    {"name":"almond:conan:reference","value":binary.reference},
                    {"name":"almond:conan:context","value":binary.context}
                ]
            });
            if let Some(license) = node["license"]
                .as_str()
                .filter(|license| !license.is_empty())
            {
                component["licenses"] = json!([{"license":{"name":license}}]);
            }
            if let Some(url) = node["url"].as_str().filter(|url| !url.is_empty()) {
                component["externalReferences"] = json!([{"type":"vcs","url":url}]);
            }
            if binary.reference == self.receipt.reference && binary.context == "host" {
                root = Some(component);
            } else {
                components.insert(identity.clone(), component);
            }
            let children = node["dependencies"]
                .as_object()
                .into_iter()
                .flat_map(|edges| edges.iter())
                .filter(|(_, edge)| edge["skip"].as_bool() != Some(true))
                .filter_map(|(child, _)| self.binaries.get(child).map(self::identity))
                .collect::<BTreeSet<_>>();
            relations.push(json!({"ref": identity, "dependsOn": children}));
        }
        let root = root.ok_or("package receipt does not match the recorded Conan graph")?;
        Ok(json!({
            "$schema":"http://cyclonedx.org/schema/bom-1.6.schema.json",
            "bomFormat":"CycloneDX", "specVersion":"1.6", "version":1,
            "metadata":{"component":root},
            "components":components.into_values().collect::<Vec<_>>(),
            "dependencies":relations,
        }))
    }
}

pub fn write_sbom(root: &Path, directory: &Path) -> Result<Value> {
    let record = Record::read(directory)?;
    let output = directory.join("sbom.json");
    storage::publish(
        root,
        &directory.join("sbom-inventory.json"),
        BTreeMap::from([(output.clone(), serde_json::to_vec_pretty(&record.sbom()?)?)]),
    )?;
    Ok(json!({"reference": record.receipt.reference, "sbom": output}))
}

pub fn bundle(root: &Path, directory: &Path, conan: Conan<'_>) -> Result<Value> {
    let record = Record::read(directory)?;
    let release_directory = storage::workspace_directory(root, &directory.join("release"))?;
    let graph = directory.join("graph.json");
    let lock = directory.join("conan.lock");
    if !lock.is_file() {
        return Err("this package has no recorded producer lock; run package create again".into());
    }
    let mut list = parsed(&conan.run(
        [
            OsString::from("list"),
            "--graph".into(),
            graph.as_os_str().into(),
            "--format=json".into(),
        ],
        "conan-bundle-list-",
    )?)?;
    let nodes = record.graph["graph"]["nodes"]
        .as_object()
        .ok_or("missing Conan graph nodes")?;
    let recipes = nodes
        .values()
        .filter_map(|node| node["python_requires"].as_object())
        .flat_map(|recipes| recipes.keys())
        .collect::<BTreeSet<_>>();
    for recipe in recipes {
        let extra = parsed(&conan.run(["list", recipe, "--format=json"], "conan-bundle-recipe-")?)?;
        merge_list(&mut list, extra)?;
    }
    let staging = tempfile::tempdir_in(&release_directory)?;
    let stage = staging.path();
    let package_list = stage.join("package-list.json");
    fs::write(&package_list, serde_json::to_vec_pretty(&list)?)?;
    let archive = stage.join("packages.tgz");
    conan.run(
        [
            OsString::from("cache"),
            "save".into(),
            "--list".into(),
            package_list.as_os_str().into(),
            "--file".into(),
            archive.as_os_str().into(),
        ],
        "conan-bundle-save-",
    )?;
    let consumer_lock = stage.join("conan.lock");
    conan.run(
        [
            OsString::from("lock"),
            "add".into(),
            "--requires".into(),
            recipe_reference(&record.receipt.reference)?.into(),
            "--lockfile".into(),
            lock.as_os_str().into(),
            "--lockfile-out".into(),
            consumer_lock.as_os_str().into(),
        ],
        "conan-bundle-lock-",
    )?;
    for name in ["host.profile", "build.profile"] {
        fs::copy(directory.join(name), stage.join(name))?;
    }
    if directory.join("MODULE.bazel.lock").is_file() {
        fs::copy(
            directory.join("MODULE.bazel.lock"),
            stage.join("MODULE.bazel.lock"),
        )?;
    }
    fs::write(
        stage.join("sbom.json"),
        serde_json::to_vec_pretty(&record.sbom()?)?,
    )?;
    copy_runtime(&conan, &record.binaries, stage)?;
    let manifest = Manifest {
        reference: record.receipt.reference,
        binaries: indexed(record.binaries)?,
        files: inventory(stage)?,
    };
    let bytes = serde_json::to_vec_pretty(&manifest)?;
    let id = blake3::hash(&bytes).to_hex().to_string();
    fs::write(stage.join("manifest.json"), bytes)?;
    let release = release_directory.join(&id);
    if release.exists() {
        verify(&release, &manifest.files)?;
    } else {
        fs::rename(stage, &release)?;
    }
    storage::write_if_changed(&release_directory.join("current"), id.as_bytes())?;
    Ok(
        json!({"reference": manifest.reference, "release": release, "manifest": release.join("manifest.json")}),
    )
}

pub fn replay(
    root: &Path,
    directory: &Path,
    mut conan: Conan<'_>,
    consumer: &Path,
) -> Result<Value> {
    let release_directory = dunce::canonicalize(directory.join("release"))?;
    let id = fs::read_to_string(release_directory.join("current"))?;
    if id.len() != 64 || !id.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err("invalid current package bundle ID".into());
    }
    let release = release_directory.join(&id);
    if fs::symlink_metadata(&release)?.file_type().is_symlink() {
        return Err("package bundle directory is a symbolic link".into());
    }
    let manifest_bytes = fs::read(release.join("manifest.json"))?;
    if blake3::hash(&manifest_bytes).to_hex().as_str() != id {
        return Err("the package bundle manifest differs from its ID".into());
    }
    let manifest: Manifest = serde_json::from_slice(&manifest_bytes)?;
    verify(&release, &manifest.files)?;
    let scratch = tempfile::tempdir_in(directory)?;
    conan.home = scratch.path().join("conan-home");
    conan.offline = true;
    conan.run(
        [
            OsString::from("cache"),
            "restore".into(),
            release.join("packages.tgz").into_os_string(),
        ],
        "conan-replay-restore-",
    )?;
    let inspected_graph = scratch.path().join("graph.json");
    let mut args = vec![
        OsString::from("install"),
        root.join(consumer).into_os_string(),
        "--no-remote".into(),
        "--build=never".into(),
        "--lockfile".into(),
        release.join("conan.lock").into_os_string(),
        "--output-folder".into(),
        scratch.path().join("outputs").into_os_string(),
        "--format=json".into(),
        "--out-file".into(),
        inspected_graph.as_os_str().into(),
    ];
    args.extend(profile_arguments(
        &release.join("host.profile"),
        &release.join("build.profile"),
    ));
    let output = conan.run(args, "conan-replay-install-")?;
    let bytes = fs::read(inspected_graph)?;
    let graph = output.stdout.with_file_name("graph.json");
    storage::write_if_changed(&graph, &bytes)?;
    let resolved = indexed(binaries(&serde_json::from_slice(&bytes)?)?)?;
    if resolved != manifest.binaries {
        return Err(format!(
            "the replayed Conan binaries or configuration differ; graph: {}",
            graph.display()
        )
        .into());
    }
    Ok(json!({"reference": manifest.reference, "verified": true, "graph": graph, "output": output}))
}

fn copy_runtime(
    conan: &Conan<'_>,
    binaries: &BTreeMap<String, Binary>,
    destination: &Path,
) -> Result<()> {
    for binary in binaries.values().filter(|row| row.context == "host") {
        let output = conan.run(
            ["cache", "path", binary.reference.as_str()],
            "conan-bundle-path-",
        )?;
        let package = dunce::canonicalize(fs::read_to_string(output.stdout)?.trim())?;
        for file in walkdir::WalkDir::new(&package) {
            let file = file?;
            if !file.file_type().is_file() {
                continue;
            }
            let path = file.path();
            let extension = path.extension();
            let output = if extension.is_some_and(|suffix| suffix.eq_ignore_ascii_case("dll")) {
                let file_name = file.file_name().to_ascii_lowercase();
                destination.join("runtime").join(file_name)
            } else if extension.is_some_and(|suffix| suffix.eq_ignore_ascii_case("pdb")) {
                let tag = blake3::hash(binary.reference.as_bytes()).to_hex();
                destination
                    .join("symbols")
                    .join(&tag.as_str()[..12])
                    .join(path.strip_prefix(&package)?)
            } else {
                continue;
            };
            if output.exists() && sha256(&output)? != sha256(path)? {
                return Err(format!("different files would occupy {}", output.display()).into());
            }
            fs::create_dir_all(output.parent().expect("package bundle directory"))?;
            fs::copy(path, output)?;
        }
    }
    Ok(())
}

fn parse_reference(node: &Value) -> Option<String> {
    let reference = node["ref"].as_str()?.split('#').next()?;
    let revision = node["rrev"].as_str()?;
    let id = node["package_id"].as_str()?;
    let binary = node["prev"].as_str()?;
    Some(format!("{reference}#{revision}:{id}#{binary}"))
}

fn binaries(graph: &Value) -> Result<BTreeMap<String, Binary>> {
    let nodes = graph["graph"]["nodes"]
        .as_object()
        .ok_or("missing Conan graph nodes")?;
    Ok(nodes
        .iter()
        .filter_map(|(id, node)| {
            Some((
                id.clone(),
                Binary {
                    reference: parse_reference(node)?,
                    context: node["context"].as_str()?.to_owned(),
                    settings: node["settings"].clone(),
                    options: node["options"].clone(),
                },
            ))
        })
        .collect())
}

fn identity(binary: &Binary) -> String {
    format!("conan:{}:{}", binary.context, binary.reference)
}

fn indexed(binaries: BTreeMap<String, Binary>) -> Result<BTreeMap<String, Binary>> {
    let mut index = BTreeMap::new();
    for binary in binaries.into_values() {
        let key = identity(&binary);
        if let Some(previous) = index.insert(key, binary.clone())
            && previous != binary
        {
            return Err(
                "duplicate Conan binary reference with different settings or options".into(),
            );
        }
    }
    Ok(index)
}

fn parsed(output: &crate::process::CommandOutput) -> Result<Value> {
    Ok(serde_json::from_slice(&fs::read(&output.stdout)?)?)
}

fn merge_list(list: &mut Value, extra: Value) -> Result<()> {
    let list = list
        .as_object_mut()
        .ok_or("invalid Conan cache package list")?;
    let extra = extra.as_object().ok_or("invalid Conan recipe list")?;
    for (location, packages) in extra {
        let packages = packages
            .as_object()
            .ok_or("invalid Conan recipe location")?;
        let destination = list
            .entry(location.clone())
            .or_insert_with(|| json!({}))
            .as_object_mut()
            .ok_or("invalid Conan cache location")?;
        for (reference, entry) in packages {
            destination
                .entry(reference.clone())
                .or_insert_with(|| entry.clone());
        }
    }
    Ok(())
}

fn inventory(directory: &Path) -> Result<BTreeMap<PathBuf, String>> {
    let mut files = BTreeMap::new();
    for entry in walkdir::WalkDir::new(directory) {
        let entry = entry?;
        let path = entry.path().strip_prefix(directory)?;
        if entry.file_type().is_symlink() {
            return Err(format!(
                "package bundle contains a symbolic link: {}",
                path.display()
            )
            .into());
        }
        if entry.file_type().is_file() && path != Path::new("manifest.json") {
            files.insert(path.to_owned(), sha256(entry.path())?);
        }
    }
    Ok(files)
}

fn verify(directory: &Path, expected: &BTreeMap<PathBuf, String>) -> Result<()> {
    if fs::symlink_metadata(directory)?.file_type().is_symlink() {
        return Err("package bundle directory is a symbolic link".into());
    }
    if expected.keys().any(|path| {
        !path
            .components()
            .all(|component| matches!(component, Component::Normal(_)))
    }) {
        return Err("invalid artifact path in the package bundle".into());
    }
    let actual = inventory(directory)?;
    if &actual != expected {
        let first = expected
            .iter()
            .find(|(path, hash)| actual.get(*path) != Some(*hash))
            .map(|(path, _)| path.display().to_string())
            .unwrap_or_else(|| "extra files".into());
        return Err(format!("package bundle failed SHA-256 verification: {first}").into());
    }
    Ok(())
}
