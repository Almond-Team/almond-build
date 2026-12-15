use super::{Conan, Graph, Result, extensions, profile_arguments};
use crate::bazel::Bazel;
use crate::build::{stage_for, workspace_lock};
use crate::model::{Backend, ProjectSpec, ResolvedProject, TargetKind, Visibility};
use crate::process::{self, Cancellation};
use crate::project_files::{self, ItemKind};
use crate::settings::Tool;
use crate::storage::{self, workspace_directory};
use crate::xmake::Xmake;
use clap::{Args, Subcommand};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsString;
use std::fs;
use std::path::{Path, PathBuf};

mod delivery;

#[derive(Subcommand)]
pub enum Command {
    /// Build and publish the selected configuration into the local Conan cache.
    Create {
        #[command(flatten)]
        selection: Selection,
        /// Allow Conan to build missing dependency binaries.
        #[arg(long)]
        build_missing: bool,
    },
    /// Run a standalone Conan test_package recipe against the package just created.
    Verify {
        #[command(flatten)]
        selection: Selection,
        #[arg(long)]
        consumer: PathBuf,
    },
    /// Bundle the recorded Conan binaries, locks, profiles, DLLs and symbols.
    Bundle {
        #[command(flatten)]
        selection: Selection,
    },
    /// Write a CycloneDX SBOM from the package's recorded dependency graph.
    Sbom {
        #[command(flatten)]
        selection: Selection,
    },
    /// Restore a verified bundle into an isolated Conan cache, then compare the resolved binaries.
    Replay {
        #[command(flatten)]
        selection: Selection,
        /// Conan consumer directory, relative to the workspace or absolute.
        #[arg(long)]
        consumer: PathBuf,
    },
    /// Transfer artifacts between Conan caches.
    Cache {
        #[command(subcommand)]
        action: Cache,
    },
}

#[derive(Subcommand)]
pub enum Cache {
    /// Save a set of Conan references into an archive.
    Export {
        archive: PathBuf,
        #[arg(long, default_value = "*")]
        reference: String,
    },
    /// Restore a previously exported archive into the workspace's Conan cache.
    Import { archive: PathBuf },
}

#[derive(Args)]
pub struct Selection {
    #[arg(long)]
    profile: Option<String>,
    #[arg(long)]
    backend: Option<Backend>,
    #[arg(long)]
    offline: bool,
}

impl Command {
    pub fn operation(&self) -> &'static str {
        match self {
            Self::Create { .. } => "package.create",
            Self::Verify { .. } => "package.verify",
            Self::Bundle { .. } => "package.bundle",
            Self::Sbom { .. } => "package.sbom",
            Self::Replay { .. } => "package.replay",
            Self::Cache {
                action: Cache::Export { .. },
            } => "package.cache.export",
            Self::Cache {
                action: Cache::Import { .. },
            } => "package.cache.import",
        }
    }
}

#[derive(Serialize, Deserialize)]
struct Receipt {
    reference: String,
    directory: PathBuf,
    graph: PathBuf,
    profile: String,
    backend: Backend,
}

pub fn execute(root: &Path, project: &mut ProjectSpec, command: Command) -> Result<Value> {
    if let Command::Cache { action } = command {
        return cache(root, project, action);
    }
    let selection = match &command {
        Command::Create { selection, .. }
        | Command::Verify { selection, .. }
        | Command::Bundle { selection }
        | Command::Sbom { selection }
        | Command::Replay { selection, .. } => selection,
        Command::Cache { .. } => unreachable!("cache transfers are independent of profiles"),
    };
    let declared = project.package.as_ref().and_then(|row| row.backend);
    if declared.is_some() && selection.backend.is_some() && declared != selection.backend {
        return Err("the package declares a different backend in the project manifest".into());
    }
    project.backend = selection.backend.or(declared).unwrap_or(project.backend);
    let (profile, _) = project.profile(selection.profile.as_deref())?;
    let resolved = project.resolve_default(Some(profile), project.backend)?;
    if matches!(command, Command::Create { .. })
        && !project.native
        && project.backend == Backend::Bazel
    {
        crate::bazel::managed::validate(&resolved)?;
    }
    let cancellation = Cancellation::from_console()?;
    let _guard = workspace_lock(root, &cancellation)?;
    let stage = workspace_directory(root, &stage_for(root, project, profile)?)?;
    let directory = workspace_directory(root, &stage.join("package"))?;
    let conan = Conan::new(
        root,
        &stage,
        selection.offline,
        &project.settings,
        &cancellation,
    )?;
    let receipt_path = directory.join("package.json");
    let host = stage.join("host.profile");
    let build = stage.join("build.profile");
    let packaged_host = directory.join("host.profile");
    let packaged_build = directory.join("build.profile");
    match &command {
        Command::Bundle { .. } => return delivery::bundle(root, &directory, conan),
        Command::Sbom { .. } => return delivery::write_sbom(root, &directory),
        Command::Replay { consumer, .. } => {
            return delivery::replay(root, &directory, conan, consumer);
        }
        _ => {}
    }
    if let Command::Verify { consumer, .. } = command {
        let receipt: Receipt = serde_json::from_slice(&fs::read(receipt_path)?)?;
        let reference = recipe_reference(&receipt.reference)?;
        let mut args = vec![
            "test".into(),
            root.join(consumer).into_os_string(),
            reference.into(),
            "--build=never".into(),
        ];
        args.extend(profile_arguments(&packaged_host, &packaged_build));
        conan.push_remote(&mut args);
        let output = conan.run(args, "conan-package-verify-")?;
        return Ok(json!({"tested": receipt.reference, "output": output}));
    }

    let listed = conan.run(
        ["editable", "list", "--format=json"],
        "conan-package-editables-",
    )?;
    if !serde_json::from_slice::<BTreeMap<String, Value>>(&fs::read(listed.stdout)?)?.is_empty() {
        return Err("package creation needs a Conan cache without active editables".into());
    }
    let build_missing = matches!(
        command,
        Command::Create {
            build_missing: true,
            ..
        }
    );
    let (graph, mut prepared, clang) = conan.prepare(project, profile, build_missing)?;
    let mut args;
    let name;
    let scratch;
    if project.native {
        let recipe = root.join("conanfile.py");
        let inspected = conan.run(
            [
                OsString::from("inspect"),
                recipe.clone().into_os_string(),
                "--format=json".into(),
            ],
            "conan-package-inspect-",
        )?;
        let attributes: Value = serde_json::from_slice(&fs::read(inspected.stdout)?)?;
        name = attributes["name"]
            .as_str()
            .ok_or("native recipe has no Conan package name")?
            .to_owned();
        args = vec![
            "create".into(),
            recipe.into_os_string(),
            format!("--build={name}/*").into(),
        ];
        if project.backend == Backend::Xmake {
            let tool = project
                .settings
                .tool(Tool::Xmake, root)
                .expect("Xmake default");
            let executable = process::find_executable(tool.value.as_os_str(), root)?;
            args.extend([
                "-c:h".into(),
                literal_conf("user.almond:xmake", &executable),
            ]);
        } else {
            let tool = project
                .settings
                .tool(Tool::Bazel, root)
                .expect("Bazel default");
            let executable = process::find_executable(tool.value.as_os_str(), root)?;
            args.extend([
                "-c:h".into(),
                literal_conf("user.almond:bazel", &executable),
            ]);
        }
    } else {
        let spec = Specification::new(project, &resolved)?;
        name = project.name.clone();
        scratch = tempfile::Builder::new()
            .prefix("candidate-")
            .tempdir_in(&directory)?;
        let base = scratch.path();
        let payload = base.join("payload");
        fs::create_dir(&payload)?;
        let mut files = spec.source_files(root, &resolved)?;
        match project.backend {
            Backend::Xmake => {
                let xmake = Xmake::new(
                    root,
                    &stage,
                    None,
                    clang.as_ref(),
                    &project.settings,
                    &cancellation,
                    None,
                )?;
                xmake.prepare(project, &resolved, &graph, &mut prepared, Vec::new())?;
                for (id, component) in &spec.components {
                    if component.kind == TargetKind::HeaderOnly {
                        continue;
                    }
                    let alias = resolved.targets[id].name(id);
                    xmake.build(Some(alias), Vec::new(), false)?;
                    let output =
                        crate::xmake::artifacts(root, &stage, &project.settings).join("bin");
                    if component.kind == TargetKind::Executable {
                        files.insert(
                            PathBuf::from("bin").join(format!("{alias}.exe")),
                            output.join(format!("{alias}.exe")),
                        );
                    } else {
                        files.insert(
                            PathBuf::from("lib").join(format!("{alias}.lib")),
                            output.join(format!("{alias}.lib")),
                        );
                    }
                    if component.shared() {
                        files.insert(
                            PathBuf::from("bin").join(format!("{alias}.dll")),
                            output.join(format!("{alias}.dll")),
                        );
                    }
                }
            }
            Backend::Bazel => {
                let mut bazel = Bazel::new(
                    root,
                    &stage,
                    &project.settings,
                    resolved.configuration,
                    selection.offline,
                    &cancellation,
                )?;
                bazel.use_package_root(&project.settings, &stage)?;
                let candidate = crate::bazel::managed::stage(
                    root, &stage, project, &resolved, &graph, &mut bazel,
                )?;
                for (id, component) in &spec.components {
                    if component.kind == TargetKind::HeaderOnly {
                        continue;
                    }
                    let label = crate::bazel::managed::target(&resolved, id)?;
                    if component.kind == TargetKind::Executable {
                        let binary = bazel_artifact(&bazel, &label, "exe")?;
                        let alias = resolved.targets[id].name(id);
                        files.insert(PathBuf::from("bin").join(format!("{alias}.exe")), binary);
                        continue;
                    }
                    let alias = &component.libs[0];
                    let library = if component.shared() {
                        let binary = bazel_artifact(&bazel, &format!("{label}.dll"), "dll")?;
                        files.insert(PathBuf::from("bin").join(format!("{alias}.dll")), binary);
                        bazel_artifact(&bazel, &format!("{label}_import_library"), "lib")?
                    } else {
                        bazel_artifact(&bazel, &label, "lib")?
                    };
                    files.insert(PathBuf::from("lib").join(format!("{alias}.lib")), library);
                }
                candidate.commit(&bazel, project, &resolved, &mut prepared)?;
            }
        }
        for (destination, source) in files {
            let destination = payload.join(destination);
            fs::create_dir_all(destination.parent().expect("package file directory"))?;
            fs::copy(source, destination)?;
        }
        let hooks = extensions::Generate::for_package(root, &resolved)?;
        fs::write(base.join("hooks.json"), serde_json::to_vec(&hooks)?)?;
        let recipe = base.join("conanfile.py");
        fs::write(&recipe, spec.recipe()?)?;
        args = vec![
            "export-pkg".into(),
            recipe.into_os_string(),
            "--output-folder".into(),
            base.as_os_str().into(),
        ];
    }
    args.extend(profile_arguments(&host, &build));
    let active_lock = prepared.lockfile;
    let lock = fs::read(&active_lock)?;
    let staging = tempfile::tempdir_in(&directory)?;
    let graph_output = staging.path().join("graph.json");
    args.extend([
        "--lockfile".into(),
        active_lock.as_os_str().into(),
        "--format=json".into(),
        "--out-file".into(),
        graph_output.as_os_str().into(),
    ]);
    conan.push_remote(&mut args);
    let output = conan.run(args, "conan-package-create-")?;
    if fs::read(&active_lock)? != lock {
        return Err(
            "the Conan lock changed while packaging; retry before publishing a receipt".into(),
        );
    }
    let receipt = package_receipt(&graph_output, &name, &directory, profile, project.backend)?;
    let mut value = serde_json::to_value(&receipt)?;
    value["output"] = serde_json::to_value(output)?;
    let mut files = BTreeMap::from([
        (receipt_path, serde_json::to_vec_pretty(&receipt)?),
        (receipt.graph.clone(), fs::read(graph_output)?),
        (packaged_host, fs::read(host)?),
        (packaged_build, fs::read(build)?),
        (directory.join("conan.lock"), lock),
    ]);
    let module_lock = root.join("MODULE.bazel.lock");
    if project.backend == Backend::Bazel && module_lock.is_file() {
        files.insert(directory.join("MODULE.bazel.lock"), fs::read(module_lock)?);
    }
    storage::publish(root, &directory.join("inventory.json"), files)?;
    Ok(value)
}

fn cache(root: &Path, project: &ProjectSpec, action: Cache) -> Result<Value> {
    let cancellation = Cancellation::from_console()?;
    let _guard = workspace_lock(root, &cancellation)?;
    let directory = workspace_directory(root, Path::new("build/almond/package-cache"))?;
    let conan = Conan::new(root, &directory, true, &project.settings, &cancellation)?;
    match action {
        Cache::Export { archive, reference } => {
            let archive = root.join(archive);
            let parent = archive.parent().ok_or("archive has no parent directory")?;
            if archive.try_exists()? {
                return Err(format!("archive already exists: {}", archive.display()).into());
            }
            let candidate = tempfile::Builder::new()
                .suffix(".tgz")
                .tempfile_in(parent)?;
            let output = conan.run(
                [
                    OsString::from("cache"),
                    "save".into(),
                    reference.into(),
                    "--file".into(),
                    candidate.path().as_os_str().into(),
                ],
                "conan-cache-export-",
            )?;
            candidate.as_file().sync_all()?;
            candidate.persist_noclobber(&archive)?;
            Ok(json!({"archive": archive, "output": output}))
        }
        Cache::Import { archive } => {
            let archive = dunce::canonicalize(root.join(archive))?;
            if !archive.is_file() {
                return Err("select a Conan cache archive".into());
            }
            let output = conan.run(
                [
                    OsString::from("cache"),
                    "restore".into(),
                    archive.as_os_str().into(),
                ],
                "conan-cache-import-",
            )?;
            Ok(json!({"archive": archive, "output": output}))
        }
    }
}

fn literal_conf(key: &str, path: &Path) -> OsString {
    let mut value = OsString::from(key);
    value.push("=");
    value.push(path);
    value
}

fn package_receipt(
    graph_path: &Path,
    name: &str,
    directory: &Path,
    profile: &str,
    backend: Backend,
) -> Result<Receipt> {
    let graph = Graph::read(graph_path)?;
    let node = graph
        .nodes
        .values()
        .find(|row| row.name.as_deref() == Some(name) && row.context == "host")
        .ok_or("Conan did not return a packaged host node")?;
    let reference = node
        .reference
        .as_deref()
        .ok_or("Conan package has no recipe reference")?;
    let recipe = reference.split('#').next().expect("recipe reference");
    let revision = node
        .rrev
        .as_deref()
        .ok_or("Conan package has no recipe revision")?;
    let package = node
        .package_id
        .as_deref()
        .ok_or("Conan package has no binary ID")?;
    let binary = node
        .prev
        .as_deref()
        .ok_or("Conan package has no binary revision")?;
    Ok(Receipt {
        reference: format!("{recipe}#{revision}:{package}#{binary}"),
        graph: directory.join("graph.json"),
        directory: directory.to_owned(),
        profile: profile.to_owned(),
        backend,
    })
}

fn recipe_reference(reference: &str) -> Result<&str> {
    reference
        .split_once(':')
        .map(|(recipe, _)| recipe)
        .ok_or_else(|| "invalid pinned package reference".into())
}

fn bazel_artifact(bazel: &Bazel<'_>, label: &str, extension: &str) -> Result<PathBuf> {
    bazel.execute("build", Some(label), Vec::new())?;
    let matches = bazel
        .outputs(label)?
        .into_iter()
        .filter(|row| row.label == label)
        .flat_map(|row| row.files)
        .filter(|file| {
            file.extension()
                .is_some_and(|suffix| suffix.eq_ignore_ascii_case(extension))
        })
        .collect::<Vec<_>>();
    match matches.as_slice() {
        [file] if file.is_file() => Ok(file.clone()),
        _ => {
            Err(format!("expected one .{extension} artifact for {label}, found {matches:?}").into())
        }
    }
}

#[derive(Serialize)]
struct Specification {
    name: String,
    version: String,
    kind: &'static str,
    host: Vec<String>,
    build: Vec<String>,
    components: BTreeMap<String, Component>,
}

#[derive(Serialize)]
struct Component {
    #[serde(skip)]
    kind: TargetKind,
    libs: Vec<String>,
    system_libs: Vec<String>,
    defines: Vec<String>,
    requires: BTreeSet<String>,
    runtime_libraries: Vec<String>,
    includedirs: Vec<&'static str>,
    bindirs: Vec<&'static str>,
}

impl Component {
    fn shared(&self) -> bool {
        self.kind == TargetKind::Shared
    }
}

impl Specification {
    fn new(project: &ProjectSpec, resolved: &ResolvedProject<'_>) -> Result<Self> {
        let package = project
            .package
            .as_ref()
            .ok_or("declare package in almond.lua before creating a package")?;
        let components = package
            .components
            .iter()
            .filter_map(|name| resolved.targets.get(name).map(|row| (name, row)))
            .map(|(name, row)| {
                let kind = row.kind.ok_or("unvalidated package component")?;
                if !matches!(
                    kind,
                    TargetKind::Static
                        | TargetKind::Library
                        | TargetKind::Shared
                        | TargetKind::HeaderOnly
                        | TargetKind::Executable
                ) {
                    return Err(format!(
                        "package component {name:?} must be a library or executable"
                    )
                    .into());
                }
                let static_library = matches!(kind, TargetKind::Static | TargetKind::Library);
                let mut requires = BTreeSet::new();
                for edge in row
                    .fields
                    .public_deps
                    .iter()
                    .chain(row.fields.deps.iter().filter(|_| static_library))
                {
                    if !package.components.contains(edge) {
                        return Err(format!(
                            "package component {name:?} requires unpackaged component {edge:?}"
                        )
                        .into());
                    }
                    requires.insert(edge.clone());
                }
                let runtime_libraries = resolved
                    .runtime_dependencies(row)
                    .into_iter()
                    .map(|edge| {
                        if !package.components.iter().any(|name| name == edge) {
                            return Err(format!(
                                "package component {name:?} requires unpackaged runtime {edge:?}"
                            )
                            .into());
                        }
                        Ok(resolved.targets[edge].name(edge).to_owned())
                    })
                    .collect::<Result<Vec<_>>>()?;
                for requirement in &resolved.dependencies.host {
                    let dependency = requirement
                        .reference
                        .split_once('/')
                        .ok_or("invalid Conan requirement")?
                        .0;
                    for binding in &requirement.bindings {
                        if binding.target == *name
                            && (static_library || matches!(binding.visibility, Visibility::Public))
                        {
                            requires.insert(if binding.component.contains("::") {
                                binding.component.clone()
                            } else {
                                let component = if binding.component == "root" {
                                    dependency
                                } else {
                                    &binding.component
                                };
                                format!("{dependency}::{component}")
                            });
                        }
                    }
                }
                Ok((
                    name.clone(),
                    Component {
                        kind,
                        libs: (!matches!(kind, TargetKind::HeaderOnly | TargetKind::Executable))
                            .then(|| row.name(name).to_owned())
                            .into_iter()
                            .collect(),
                        system_libs: if static_library {
                            row.fields.syslinks.clone()
                        } else {
                            Vec::new()
                        },
                        defines: row.fields.public_defines.clone(),
                        requires,
                        runtime_libraries,
                        includedirs: (!row.fields.headers.is_empty())
                            .then_some("include")
                            .into_iter()
                            .collect(),
                        bindirs: (matches!(kind, TargetKind::Shared | TargetKind::Executable))
                            .then_some("bin")
                            .into_iter()
                            .collect(),
                    },
                ))
            })
            .collect::<Result<BTreeMap<_, _>>>()?;
        let mut artifacts = BTreeSet::new();
        for (name, component) in &components {
            if component.kind != TargetKind::HeaderOnly
                && !artifacts.insert(resolved.targets[name].name(name).to_ascii_lowercase())
            {
                return Err(
                    format!("duplicate package artifact name for component {name:?}").into(),
                );
            }
        }
        let kind = if components[&package.main_target].kind == TargetKind::Executable {
            "application"
        } else if components.values().any(Component::shared) {
            "shared-library"
        } else if components.values().any(|row| !row.libs.is_empty()) {
            "static-library"
        } else {
            "header-library"
        };
        Ok(Self {
            name: project.name.clone(),
            version: package.version.clone(),
            kind,
            host: resolved
                .dependencies
                .host
                .iter()
                .map(|row| row.reference.clone())
                .collect(),
            build: resolved
                .dependencies
                .build
                .iter()
                .map(|row| row.reference.clone())
                .collect(),
            components,
        })
    }

    fn source_files(
        &self,
        root: &Path,
        resolved: &ResolvedProject<'_>,
    ) -> Result<BTreeMap<PathBuf, PathBuf>> {
        let mut files = BTreeMap::new();
        for name in self.components.keys() {
            let target = &resolved.targets[name];
            for (relative, kind) in project_files::collect_files(root, target)?.0 {
                let destination = match kind {
                    ItemKind::Header => {
                        let logical = target
                            .fields
                            .public_includes
                            .iter()
                            .filter_map(|base| relative.strip_prefix(base).ok())
                            .min_by_key(|path| path.components().count())
                            .unwrap_or_else(|| {
                                relative.strip_prefix("include").unwrap_or(&relative)
                            });
                        PathBuf::from("include").join(logical)
                    }
                    ItemKind::Other => PathBuf::from("res").join(name).join(&relative),
                    _ => continue,
                };
                let source = dunce::canonicalize(root.join(relative))?;
                if !source.starts_with(root) {
                    return Err(format!(
                        "package input leaves the workspace: {}",
                        source.display()
                    )
                    .into());
                }
                if let Some(previous) = files.insert(destination.clone(), source.clone())
                    && previous != source
                {
                    return Err(
                        format!("multiple package inputs for {}", destination.display()).into(),
                    );
                }
            }
        }
        Ok(files)
    }

    fn recipe(&self) -> Result<String> {
        let context = format!(
            "SPEC = json.loads({})",
            serde_json::to_string(&serde_json::to_string(self)?)?
        );
        Ok(include_str!("package.py.in")
            .replace("# RUST_HOOK", include_str!("hook.py.in"))
            .replace("# RUST_CONTEXT", &context))
    }
}
