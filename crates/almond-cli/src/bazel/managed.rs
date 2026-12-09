use crate::conan::{CppInfo, Graph};
use crate::model::{ExtensionBackend, ProjectSpec, ResolvedProject};
use crate::storage::{publish, workspace_directory};
use globset::{GlobBuilder, GlobSetBuilder};
use serde::Serialize;
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
type Inputs = BTreeMap<PathBuf, Vec<u8>>;

pub(crate) const RULES: &str = r#"
bazel_dep(name = "rules_cc", version = "0.2.25")
bazel_dep(name = "platforms", version = "1.1.0")
cc_configure = use_extension("@rules_cc//cc:extensions.bzl", "cc_configure_extension")
use_repo(cc_configure, "local_config_cc")
"#;

const CONFIGURATION: &str = r#"
almond_configure = use_repo_rule("//:almond-config.bzl", "almond_configure")
almond_configure(name = "almond_config")
"#;

pub fn module_definition(project: &ProjectSpec) -> Result<String> {
    let mut name = project.name.replace(['-', '.'], "_").to_ascii_lowercase();
    if !name.as_bytes().first().is_some_and(u8::is_ascii_lowercase) {
        name.insert_str(0, "almond_");
    }
    let version = project
        .package
        .as_ref()
        .map_or("0.1.0", |package| package.version.as_str());
    let mut definition = format!(
        "module(name = {}, version = {})\n{RULES}",
        quoted(&name)?,
        quoted(version)?
    );
    for (name, version) in &project.bazel_modules {
        definition.push_str(&format!(
            "bazel_dep(name = {}, version = {})\n",
            quoted(name)?,
            quoted(version)?
        ));
    }
    definition.push_str(CONFIGURATION);
    Ok(definition)
}

pub(crate) const PLATFORMS: &str = r#"
platform(
    name = "msvc",
    constraint_values = [
        "@platforms//cpu:x86_64",
        "@platforms//os:windows",
        "@rules_cc//cc/private/toolchain:msvc",
    ],
)
platform(
    name = "clang_cl",
    constraint_values = [
        "@platforms//cpu:x86_64",
        "@platforms//os:windows",
        "@rules_cc//cc/private/toolchain:clang-cl",
    ],
)
"#;

#[derive(Default, Serialize)]
struct Component {
    includedirs: Vec<String>,
    defines: Vec<String>,
    archives: Vec<String>,
    bindirs: Vec<String>,
    system_libs: Vec<String>,
    exelinkflags: Vec<String>,
    sharedlinkflags: Vec<String>,
}

pub struct Candidate<'a> {
    root: &'a Path,
    stage: &'a Path,
    source_key: blake3::Hash,
    input_key: String,
    previous_lock: Option<Vec<u8>>,
}

pub fn validate(resolved: &ResolvedProject<'_>) -> Result<()> {
    for (name, target) in &resolved.targets {
        if target.fields.pch.is_some() || !target.fields.winresources.is_empty() {
            return Err(format!("managed Bazel target {name:?} requests a PCH or a Windows .rc compiler; scope this requirement to Xmake or use a native Bazel rule").into());
        }
    }
    Ok(())
}

pub fn stage<'a>(
    root: &'a Path,
    stage: &'a Path,
    project: &ProjectSpec,
    resolved: &ResolvedProject<'_>,
    graph: &Graph,
    bazel: &mut super::Bazel<'_>,
) -> Result<Candidate<'a>> {
    let mut inputs = files(root, resolved)?;
    let source_key = digest(&inputs);
    let input_key = crate::managed::input_key(root, project, resolved, bazel.executable())?;
    let previous_lock = read_lock(root)?;
    add(&mut inputs, "MODULE.bazel", module_definition(project)?)?;
    add(
        &mut inputs,
        "almond-config.bzl",
        include_str!("managed_repo.bzl"),
    )?;
    add(
        &mut inputs,
        "almond-targets.bzl",
        include_str!("../../../../resources/templates/managed-bazel-targets.bzl.in"),
    )?;
    let mut packages = BTreeSet::from([""]);
    for row in resolved.targets.values() {
        packages.insert(row.bazel_package.as_str());
    }
    let mut extensions = BTreeMap::new();
    for (id, row) in resolved
        .extensions
        .iter()
        .filter(|(_, row)| row.backend == ExtensionBackend::Bazel)
    {
        let (source, inputs_to_copy) = crate::project_files::extension_paths(root, row)?;
        for path in std::iter::once(&source).chain(&inputs_to_copy) {
            let relative = path.strip_prefix(root)?;
            inputs.entry(relative.to_owned()).or_insert(fs::read(path)?);
            if let Some((_, Some(build))) = owner(root, relative, &packages)? {
                inputs
                    .entry(build.clone())
                    .or_insert(fs::read(root.join(build))?);
            }
        }
        let relative = source.strip_prefix(root)?;
        let (package, _) = owner(root, relative, &packages)?.expect("managed root is a package");
        let rule = relative
            .strip_prefix(Path::new(&package))?
            .to_str()
            .ok_or("Bazel labels require UTF-8")?
            .replace('\\', "/");
        let label = format!("//{package}:{rule}");
        extensions.insert(id, (label, row));
    }
    for package in packages {
        let mut content = String::from("load(\"//:almond-targets.bzl\", \"almond_targets\")\n");
        let mut references = Vec::new();
        for (index, (id, (label, row))) in extensions
            .iter()
            .filter(|(_, (_, row))| {
                row.targets
                    .iter()
                    .any(|target| resolved.targets[target].bazel_package == package)
            })
            .enumerate()
        {
            let alias = format!("_extension_{index}");
            content.push_str(&format!(
                "load({}, {alias} = {})\n",
                quoted(label)?,
                quoted(&row.symbol)?
            ));
            references.push(format!("{}: {alias}", quoted(id)?));
        }
        content.push_str(&format!(
            "\nalmond_targets({}, {{{}}})\n{}",
            quoted(package)?,
            references.join(", "),
            if package.is_empty() { PLATFORMS } else { "" }
        ));
        add(&mut inputs, Path::new(package).join("BUILD.bazel"), content)?;
    }
    let (selection, components) = data(resolved, graph)?;
    add(
        &mut inputs,
        "almond-selection.json",
        serde_json::to_vec_pretty(&selection)?,
    )?;
    add(
        &mut inputs,
        "almond-components.json",
        serde_json::to_vec_pretty(&components)?,
    )?;
    let revision = digest(&inputs).to_hex();
    let directory = workspace_directory(root, &stage.join(format!("project-{}", &revision[..16])))?;
    let outputs = inputs
        .into_iter()
        .map(|(path, bytes)| (directory.join(path), bytes))
        .collect();
    publish(root, &directory.join("almond-mirror.json"), outputs)?;
    if let Some(lock) = &previous_lock {
        crate::storage::write_if_changed(&directory.join("MODULE.bazel.lock"), lock)?;
    }
    bazel.use_managed_workspace(directory, previous_lock.is_none());
    Ok(Candidate {
        root,
        stage,
        source_key,
        input_key,
        previous_lock,
    })
}

fn owner(
    root: &Path,
    file: &Path,
    managed: &BTreeSet<&str>,
) -> Result<Option<(String, Option<PathBuf>)>> {
    for directory in file.ancestors().skip(1) {
        let package = directory
            .to_str()
            .ok_or("Bazel labels require UTF-8")?
            .replace('\\', "/");
        if managed.contains(package.as_str()) {
            return Ok(Some((package, None)));
        }
        for name in ["BUILD.bazel", "BUILD"] {
            let build = directory.join(name);
            if root.join(&build).is_file() {
                return Ok(Some((package, Some(build))));
            }
        }
    }
    Ok(None)
}

pub fn target(resolved: &ResolvedProject<'_>, exact: &str) -> Result<String> {
    if let Some(row) = resolved.targets.get(exact) {
        return Ok(format!("//{}:{}", row.bazel_package, row.name(exact)));
    }
    if let Some((key, row)) = resolved
        .targets
        .iter()
        .find(|(key, row)| exact == format!("//{}:{}", row.bazel_package, row.name(key)))
    {
        return Ok(format!("//{}:{}", row.bazel_package, row.name(key)));
    }
    Err(format!("unknown managed Bazel target {exact:?}").into())
}

impl Candidate<'_> {
    pub fn commit(
        self,
        bazel: &super::Bazel<'_>,
        project: &ProjectSpec,
        resolved: &ResolvedProject<'_>,
        conan: &mut crate::conan::PreparedConan,
    ) -> Result<()> {
        let output = fs::read(bazel.lockfile())?;
        let mut active = crate::manifest::read(self.root)?;
        active.settings.cli = project.settings.cli.clone();
        active.cli_options = project.cli_options.clone();
        let actual = active.resolve(Some(resolved.profile), resolved.backend, &BTreeMap::new())?;
        if self.previous_lock != read_lock(self.root)?
            || self
                .previous_lock
                .as_ref()
                .is_some_and(|previous| previous != &output)
            || self.input_key
                != crate::managed::input_key(self.root, &active, &actual, bazel.executable())?
            || self.source_key != digest(&files(self.root, &actual)?)
        {
            return Err(
                "managed Bazel inputs changed during preparation; retry the operation".into(),
            );
        }
        let mut files = std::mem::take(&mut conan.generated);
        files.insert(
            crate::managed::stamp(self.stage),
            preparation_key(&self.input_key, self.source_key, &output).into_bytes(),
        );
        if self.previous_lock.is_none() {
            files.insert(self.root.join("MODULE.bazel.lock"), output);
        }
        publish(self.root, &self.stage.join("managed-inventory.json"), files)?;
        Ok(())
    }
}

pub fn check_key(
    root: &Path,
    project: &ProjectSpec,
    resolved: &ResolvedProject<'_>,
    executable: &Path,
) -> Result<Option<String>> {
    let Some(lock) = read_lock(root)? else {
        return Ok(None);
    };
    let inputs = crate::managed::input_key(root, project, resolved, executable)?;
    Ok(Some(preparation_key(
        &inputs,
        digest(&files(root, resolved)?),
        &lock,
    )))
}

fn read_lock(root: &Path) -> Result<Option<Vec<u8>>> {
    match fs::read(root.join("MODULE.bazel.lock")) {
        Ok(bytes) => Ok(Some(bytes)),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
    }
}

fn preparation_key(inputs: &str, sources: blake3::Hash, lock: &[u8]) -> String {
    let mut digest = blake3::Hasher::new();
    digest.update(inputs.as_bytes());
    digest.update(sources.as_bytes());
    digest.update(lock);
    digest.finalize().to_hex().to_string()
}

fn digest(inputs: &Inputs) -> blake3::Hash {
    let mut digest = blake3::Hasher::new();
    for (path, data) in inputs {
        let path = path.as_os_str().as_encoded_bytes();
        digest.update(&(path.len() as u64).to_le_bytes());
        digest.update(path);
        digest.update(&(data.len() as u64).to_le_bytes());
        digest.update(data);
    }
    digest.finalize()
}
fn files(root: &Path, resolved: &ResolvedProject<'_>) -> Result<Inputs> {
    let mut builder = GlobSetBuilder::new();
    for path in resolved.targets.values().flat_map(|target| {
        target
            .fields
            .sources
            .iter()
            .chain(&target.fields.headers)
            .chain(&target.fields.resources)
    }) {
        builder.add(
            GlobBuilder::new(&path.replace('\\', "/"))
                .literal_separator(true)
                .build()?,
        );
    }
    let globs = builder.build()?;
    let mut result = BTreeMap::new();
    for entry in walkdir::WalkDir::new(root)
        .into_iter()
        .filter_entry(|entry| {
            entry.depth() != 1
                || !matches!(
                    entry.file_name().to_str(),
                    Some(
                        ".git"
                            | ".almond"
                            | ".venv"
                            | ".xmake"
                            | "build"
                            | "target"
                            | "graphify-out"
                    )
                )
        })
    {
        let entry = entry?;
        if !entry.file_type().is_file() {
            continue;
        }
        let relative = entry.path().strip_prefix(root)?;
        if globs.is_match(relative) {
            result.insert(relative.to_owned(), fs::read(entry.path())?);
        }
    }
    Ok(result)
}

fn data(
    resolved: &ResolvedProject<'_>,
    graph: &Graph,
) -> Result<(Value, BTreeMap<String, Component>)> {
    let mut targets = BTreeMap::new();
    for (key, target) in &resolved.targets {
        let mut row = serde_json::to_value(target)?;
        row["name"] = json!(target.name(key));
        row["bazel_package"] = json!(target.bazel_package);
        row["runtime_deps"] = json!(resolved.runtime_dependencies(target));
        for field in [
            "sources",
            "exclude_sources",
            "headers",
            "resources",
            "public_includes",
            "private_includes",
        ] {
            if let Some(values) = row[field].as_array_mut() {
                for value in values {
                    if let Some(path) = value.as_str() {
                        *value = json!(path.replace('\\', "/"));
                    }
                }
            }
        }
        targets.insert(key, row);
    }
    let mut components = BTreeMap::new();
    let mut host = Vec::new();
    for requirement in &resolved.dependencies.host {
        let (package, _) = requirement
            .reference
            .split_once('/')
            .ok_or("invalid Conan reference")?;
        let mut bindings = Vec::new();
        for binding in &requirement.bindings {
            if !resolved.targets.contains_key(&binding.target) {
                continue;
            }
            let selector = if binding.component == "root" {
                package.to_owned()
            } else if binding.component.starts_with(&format!("{package}::")) {
                binding.component.clone()
            } else {
                format!("{package}::{}", binding.component)
            };
            if !components.contains_key(&selector) {
                let mut component = Component::default();
                for row in graph.usage(package, binding)? {
                    component.add(row)?;
                }
                components.insert(selector.clone(), component);
            }
            bindings.push(json!({"target": binding.target, "selector": selector, "visibility": binding.visibility}));
        }
        host.push(json!({"reference": requirement.reference, "bindings": bindings}));
    }
    Ok((
        json!({"targets": targets, "dependencies": {"host": host}, "extensions": resolved.extensions.iter().filter(|(_, row)| row.backend == ExtensionBackend::Bazel).collect::<BTreeMap<_, _>>()}),
        components,
    ))
}

impl Component {
    fn add(&mut self, row: &CppInfo) -> Result<()> {
        for (destination, source) in [
            (&mut self.includedirs, &row.includedirs),
            (&mut self.defines, &row.defines),
            (&mut self.bindirs, &row.bindirs),
            (&mut self.system_libs, &row.system_libs),
            (&mut self.exelinkflags, &row.exelinkflags),
            (&mut self.sharedlinkflags, &row.sharedlinkflags),
        ] {
            for value in source.iter().flatten() {
                if !destination.contains(value) {
                    destination.push(value.to_owned());
                }
            }
        }
        for name in row.libs.iter().flatten() {
            let path = if Path::new(name).is_absolute() && Path::new(name).is_file() {
                Some(PathBuf::from(name))
            } else {
                row.libdirs
                    .iter()
                    .flatten()
                    .flat_map(|directory| {
                        [
                            Path::new(directory).join(name),
                            Path::new(directory).join(format!("{name}.lib")),
                        ]
                    })
                    .find(|path| path.is_file())
            }
            .ok_or_else(|| format!("Conan library {name:?} could not be located for Bazel"))?;
            let value = path
                .to_str()
                .ok_or("Bazel library path must be UTF-8")?
                .replace('\\', "/");
            if !self.archives.contains(&value) {
                self.archives.push(value);
            }
        }
        Ok(())
    }
}

fn add(inputs: &mut Inputs, path: impl Into<PathBuf>, bytes: impl Into<Vec<u8>>) -> Result<()> {
    let path = path.into();
    if inputs.insert(path.clone(), bytes.into()).is_some() {
        return Err(format!(
            "managed Bazel input {} conflicts with a generated file",
            path.display()
        )
        .into());
    }
    Ok(())
}

fn quoted(value: &str) -> Result<String> {
    Ok(serde_json::to_string(value)?)
}
