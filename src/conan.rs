use crate::model::{
    Backend, Binding, Compiler, Dependencies, Mode, Profile, ProjectSpec, Requirement,
};
use crate::process::{self, Cancellation, CommandOutput, CommandSpec};
use crate::settings::{Settings, Tool};
use crate::storage::{self, write_if_changed};
use crate::toolchain::{self, Clang, VisualStudio, WindowsTools};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::{OsStr, OsString};
use std::fs::{self, File};
use std::io::{self, BufReader};
use std::path::{Path, PathBuf};
use std::time::Duration;

pub(crate) const HOME_INPUT_FILES: &[&str] = &[
    "global.conf",
    "settings.yml",
    "settings_user.yml",
    "editable_packages.json",
    "remotes.json",
];

mod extensions;
mod policy;
pub use policy::{BuildMode, PackageBuild};
pub mod package;
pub mod sources;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Debug, thiserror::Error)]
#[error(
    "the active Conan lock cannot resolve profile {profile:?}; review a replacement with `almond deps lock preview` and `almond deps lock apply`"
)]
pub struct LockedGraph {
    profile: String,
    pub stdout: PathBuf,
    pub stderr: PathBuf,
}

pub struct Conan<'a> {
    root: &'a Path,
    stage: &'a Path,
    executable: PathBuf,
    home: PathBuf,
    offline: bool,
    remote: Option<String>,
    cancellation: &'a Cancellation,
}

#[derive(Deserialize)]
struct Report {
    graph: Graph,
}

#[derive(Deserialize)]
pub struct Graph {
    nodes: BTreeMap<String, Node>,
}

#[derive(Deserialize)]
struct Node {
    name: Option<String>,
    #[serde(rename = "ref")]
    reference: Option<String>,
    context: String,
    recipe: Option<String>,
    binary: Option<String>,
    version: Option<String>,
    rrev: Option<String>,
    prev: Option<String>,
    package_id: Option<String>,
    #[serde(default)]
    vendor: bool,
    package_folder: Option<PathBuf>,
    dependencies: BTreeMap<String, Edge>,
    cpp_info: Option<BTreeMap<String, CppInfo>>,
}

#[derive(Deserialize)]
struct Edge {
    #[serde(default)]
    direct: bool,
    #[serde(default)]
    build: bool,
    #[serde(default)]
    skip: bool,
    #[serde(default)]
    headers: bool,
    #[serde(default)]
    libs: bool,
    #[serde(default)]
    run: bool,
}

#[derive(Deserialize)]
pub struct CppInfo {
    pub includedirs: Option<Vec<String>>,
    pub libdirs: Option<Vec<String>>,
    pub bindirs: Option<Vec<String>>,
    pub libs: Option<Vec<String>>,
    pub system_libs: Option<Vec<String>>,
    pub defines: Option<Vec<String>>,
    pub cflags: Option<Vec<String>>,
    pub cxxflags: Option<Vec<String>>,
    pub sharedlinkflags: Option<Vec<String>>,
    pub exelinkflags: Option<Vec<String>>,
    requires: Option<Vec<String>>,
    properties: Option<BTreeMap<String, serde_json::Value>>,
}

#[derive(Deserialize, Serialize)]
pub struct PreparedConan {
    pub lockfile: PathBuf,
    pub graph: PathBuf,
    pub reused: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub metadata: Option<PathBuf>,
    cache: Cache,
    #[serde(skip)]
    pub generated: BTreeMap<PathBuf, Vec<u8>>,
}

#[derive(Deserialize, Serialize)]
struct Cache {
    key: String,
    reason: String,
    files: Vec<PathBuf>,
    environment: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    changed_inputs: Vec<String>,
}

impl PreparedConan {
    pub fn reusable(&self) -> bool {
        Graph::read(&self.graph).is_ok_and(|graph| graph.packages_present())
    }

    pub fn mark_reused(&mut self) {
        self.reused = true;
        self.cache.reason = "inputs-match".into();
        self.cache.changed_inputs.clear();
    }
}

struct LockInput {
    host: String,
    build: String,
    recipe: Option<String>,
}

struct ProfileInputs {
    pins: WindowsTools,
    visual_studio: Option<VisualStudio>,
    clang: Option<Clang>,
}

impl ProfileInputs {
    fn for_profile(
        &self,
        native: bool,
        profile: &Profile,
        deps: &Dependencies,
    ) -> Result<LockInput> {
        profile.windows_x64()?;
        let build_configuration = Profile {
            compiler: Compiler::Msvc,
            cppstd: 20,
            mode: Mode::Release,
            runtime: None,
            options: Default::default(),
        };
        Ok(LockInput {
            host: profile_text(
                profile,
                &self.pins,
                self.clang.as_ref(),
                self.visual_studio.as_ref(),
                &deps.host,
                &deps.options,
            )?,
            build: profile_text(
                &build_configuration,
                &self.pins,
                None,
                self.visual_studio.as_ref(),
                &deps.build,
                &BTreeMap::new(),
            )?,
            recipe: (!native).then(|| recipe_text(deps)),
        })
    }

    fn all(&self, project: &ProjectSpec) -> Result<Vec<LockInput>> {
        project
            .profiles
            .keys()
            .map(|name| {
                let resolved = project.resolve_default(Some(name), project.backend)?;
                self.for_profile(
                    project.native,
                    resolved.configuration,
                    &resolved.dependencies,
                )
            })
            .collect()
    }
}

impl<'a> Conan<'a> {
    pub fn ide_paths(&self) -> [(&'static str, &Path); 2] {
        [
            ("ALMOND_CONAN_PATH", self.executable.as_path()),
            ("CONAN_HOME", self.home.as_path()),
        ]
    }

    pub fn new(
        root: &'a Path,
        stage: &'a Path,
        offline: bool,
        settings: &Settings,
        cancellation: &'a Cancellation,
    ) -> Result<Self> {
        let executable = settings
            .tool(Tool::Conan, root)
            .expect("Conan default")
            .value;
        let home = settings
            .tool(Tool::ConanHome, root)
            .expect("Conan home default")
            .value;
        Ok(Self {
            root,
            stage,
            executable: process::find_executable(executable.as_os_str(), root)?,
            home,
            offline,
            remote: settings.conan_remote()?.map(str::to_owned),
            cancellation,
        })
    }

    pub fn prepare(
        &self,
        project: &ProjectSpec,
        profile_name: &str,
        build_missing: bool,
    ) -> Result<(Graph, PreparedConan, Option<Clang>)> {
        self.prepare_for_build(
            project,
            profile_name,
            BuildMode::for_missing(build_missing),
            "",
        )
    }

    pub(crate) fn prepare_for_build(
        &self,
        project: &ProjectSpec,
        profile_name: &str,
        package_mode: BuildMode,
        host_conf: &str,
    ) -> Result<(Graph, PreparedConan, Option<Clang>)> {
        self.prepare_profile(project, profile_name, package_mode, host_conf)
            .map_err(|source| {
                Box::new(crate::output::diagnostic::Preparation {
                    profile: profile_name.to_owned(),
                    policy: package_mode.argument(),
                    source,
                }) as Box<dyn std::error::Error>
            })
    }

    fn prepare_profile(
        &self,
        project: &ProjectSpec,
        profile_name: &str,
        package_mode: BuildMode,
        host_conf: &str,
    ) -> Result<(Graph, PreparedConan, Option<Clang>)> {
        if project.native {
            self.export_native_integration()?;
        }
        let local_sources = sources::snapshot(self.root)?;
        self.sync_vendor(None, &local_sources)?;
        let lockfile = self.root.join("conan.lock");
        let resolved = project.resolve(Some(profile_name), project.backend, &BTreeMap::new())?;
        let hooks = extensions::Generate::new(self.root, &resolved)?;
        let recipe_name = if !hooks.is_empty() {
            "conanfile.py"
        } else {
            "conanfile.txt"
        };
        let recipe = if project.native {
            native_recipe(self.root)?
        } else {
            self.stage.join(recipe_name)
        };
        let profile = resolved.configuration;
        let missing_lock = !lockfile.try_exists()?;
        let configuration = self.profile_inputs(
            project,
            matches!(profile.compiler, Compiler::ClangCl)
                || missing_lock
                    && project
                        .profiles
                        .values()
                        .any(|profile| matches!(profile.compiler, Compiler::ClangCl)),
        )?;
        let host = self.stage.join("host.profile");
        let build = self.stage.join("build.profile");
        let mut selected =
            configuration.for_profile(project.native, profile, &resolved.dependencies)?;
        add_host_conf(&mut selected.host, host_conf);
        let mut generated = BTreeMap::new();
        let inventory = self.stage.join("managed-inventory.json");
        let managed_files_present = if project.native {
            write_if_changed(&host, selected.host.as_bytes())?;
            write_if_changed(&build, selected.build.as_bytes())?;
            true
        } else {
            storage::recover(self.root, &inventory)?;
            let existing = storage::inspect_inventory(self.root, &inventory)?;
            if let Some(edited) = existing.edited.first() {
                return Err(format!(
                    "managed file was edited: {}; restore it or move it before retrying",
                    edited.display()
                )
                .into());
            }
            let contents = if hooks.is_empty() {
                selected.recipe.expect("managed recipe")
            } else {
                hooks.render(&resolved)?
            };
            generated.insert(recipe.clone(), contents.into_bytes());
            generated.insert(host.clone(), selected.host.into_bytes());
            generated.insert(build.clone(), selected.build.into_bytes());
            storage::preflight(self.root, &inventory, &generated)?;
            existing.missing.is_empty()
        };
        if missing_lock {
            let mut hosts = configuration.all(project)?;
            if !project.cli_options.is_empty() || !host_conf.is_empty() {
                let mut extra =
                    configuration.for_profile(project.native, profile, &resolved.dependencies)?;
                add_host_conf(&mut extra.host, host_conf);
                hosts.push(extra);
            }
            let bytes = self.resolve_lock(hosts, &recipe, &[], None)?;
            let mut candidate = tempfile::NamedTempFile::new_in(self.root)?;
            std::io::Write::write_all(&mut candidate, &bytes)?;
            candidate.as_file().sync_all()?;
            match candidate.persist_noclobber(&lockfile) {
                Ok(_) => {}
                Err(error) if error.error.kind() == io::ErrorKind::AlreadyExists => {}
                Err(error) => return Err(error.into()),
            }
        }
        let selected_clang = if matches!(profile.compiler, Compiler::ClangCl) {
            configuration.clang
        } else {
            None
        };

        let stamp = self.stage.join("conan-inputs.blake3");
        let input_report = self.stage.join("conan-input-categories.json");
        let graph_path = self.stage.join("conan-graph.json");
        let mut inputs = vec![recipe.as_path(), &host, &build, &lockfile];
        let requirements = self.root.join("almond-requires.json");
        if project.native && requirements.is_file() {
            inputs.push(&requirements);
        }
        let integration = self
            .root
            .join("build/almond/conan-integration/exported.blake3");
        if project.native {
            inputs.push(&integration);
        }
        let destination = self.stage.join("conan-output");
        if !self.home.join("global.conf").is_file() || !self.home.join("settings.yml").is_file() {
            self.run(["config", "home"], "conan-initialize-home-")?;
        }
        if !self.home.join("remotes.json").is_file() {
            self.run(["remote", "list"], "conan-initialize-remotes-")?;
        }
        let categories = self.input_categories(&inputs, &generated, project)?;
        let category_bytes = serde_json::to_vec(&categories)?;
        let fingerprint = blake3::hash(&category_bytes).to_hex().to_string();
        let previous = fs::read(&input_report)
            .ok()
            .and_then(|bytes| serde_json::from_slice::<BTreeMap<String, String>>(&bytes).ok());
        let prepared_metadata = if project.native {
            native_metadata(&destination, project.backend)
                .ok()
                .map(Some)
        } else {
            Some(None)
        };
        let describe_cache = |reason: &str| Cache {
            key: fingerprint.clone(),
            reason: reason.into(),
            files: inputs.iter().map(|&path| path.to_owned()).collect(),
            environment: relevant_environment(project).map(str::to_owned).collect(),
            changed_inputs: previous
                .as_ref()
                .map(|prior| {
                    categories
                        .keys()
                        .chain(prior.keys())
                        .filter(|name| categories.get(*name) != prior.get(*name))
                        .cloned()
                        .collect::<BTreeSet<_>>()
                        .into_iter()
                        .collect()
                })
                .unwrap_or_default(),
        };
        let miss = match fs::read_to_string(&stamp) {
            _ if package_mode == BuildMode::Editable => "editable-build-requested",
            Ok(prior) if prior != fingerprint => "inputs-changed",
            Ok(_) if !managed_files_present => "managed-files-missing",
            Ok(_) => match Graph::read(&graph_path) {
                Ok(graph) if !graph.packages_present() => "package-folders-missing",
                Ok(graph) => {
                    if let Some(metadata) = prepared_metadata {
                        let cache = describe_cache("inputs-match");
                        return Ok((
                            graph,
                            PreparedConan {
                                lockfile,
                                graph: graph_path,
                                reused: true,
                                metadata,
                                cache,
                                generated,
                            },
                            selected_clang,
                        ));
                    }
                    "native-metadata-unavailable"
                }
                Err(_) => "graph-unavailable",
            },
            Err(error) if error.kind() == io::ErrorKind::NotFound => "unprepared",
            Err(error) => return Err(error.into()),
        };
        let staged = if project.native {
            None
        } else {
            let temporary = tempfile::Builder::new()
                .prefix("conan-candidate-")
                .tempdir_in(self.stage)?;
            for (file, bytes) in &generated {
                let filename = file.file_name().ok_or("prepared input needs a filename")?;
                fs::write(temporary.path().join(filename), bytes)?;
            }
            Some(temporary)
        };
        let (candidate_recipe, candidate_host, candidate_build) = match &staged {
            Some(directory) => (
                directory.path().join(recipe_name),
                directory.path().join("host.profile"),
                directory.path().join("build.profile"),
            ),
            None => (recipe.clone(), host.clone(), build.clone()),
        };
        let inspection = tempfile::tempdir_in(self.stage)?;
        let inspected_graph = inspection.path().join("graph.json");
        let mut args = vec![
            "install".into(),
            candidate_recipe.as_os_str().into(),
            "--lockfile".into(),
            lockfile.as_os_str().into(),
        ];
        args.extend(profile_arguments(&candidate_host, &candidate_build));
        self.push_remote(&mut args);
        args.extend([
            package_mode.argument().into(),
            "--output-folder".into(),
            staged
                .as_ref()
                .map_or_else(
                    || destination.clone(),
                    |directory| directory.path().join("out"),
                )
                .into_os_string(),
            "--format=json".into(),
            "--out-file".into(),
            inspected_graph.as_os_str().into(),
        ]);
        self.run(args, "conan-install-").map_err(|error| {
            if let Some(process::Error::Failed { stdout, stderr, .. }) = error.downcast_ref()
                && fs::read_to_string(stderr).is_ok_and(|log| {
                    log.lines()
                        .any(|line| line.starts_with("ERROR: ") && line.contains("not in lockfile"))
                })
            {
                return Box::new(LockedGraph {
                    profile: profile_name.to_owned(),
                    stdout: stdout.clone(),
                    stderr: stderr.clone(),
                }) as Box<dyn std::error::Error>;
            }
            error
        })?;
        let graph = Graph::read(&inspected_graph)?;
        let metadata = if project.native {
            Some(native_metadata(&destination, project.backend)?)
        } else {
            None
        };
        let current_categories = self.input_categories(&inputs, &generated, project)?;
        if current_categories != categories {
            let changed = categories
                .keys()
                .chain(current_categories.keys())
                .filter(|name| categories.get(*name) != current_categories.get(*name))
                .cloned()
                .collect::<BTreeSet<_>>()
                .into_iter()
                .collect::<Vec<_>>();
            return Err(format!(
                "Conan inputs changed during install ({}); retry the operation",
                changed.join(", ")
            )
            .into());
        }
        if sources::snapshot(self.root)?.key != local_sources.key {
            return Err(
                "vendor or editable sources changed during Conan resolution; retry the operation"
                    .into(),
            );
        }
        if !hooks.is_empty()
            && extensions::Generate::new(self.root, &resolved)?.render(&resolved)?
                != hooks.render(&resolved)?
        {
            return Err(
                "Conan extension inputs changed during install; retry the operation".into(),
            );
        }
        let graph_bytes = fs::read(inspected_graph)?;
        if project.native {
            write_if_changed(&graph_path, &graph_bytes)?;
            write_if_changed(&input_report, &category_bytes)?;
            write_if_changed(&stamp, fingerprint.as_bytes())?;
        } else {
            if let Some(directory) = &staged {
                hooks.collect(&directory.path().join("out"), self.stage, &mut generated)?;
            }
            generated.insert(graph_path.clone(), graph_bytes);
            generated.insert(input_report, category_bytes);
            generated.insert(stamp, fingerprint.as_bytes().to_vec());
            storage::preflight(self.root, &inventory, &generated)?;
        }
        let cache = describe_cache(miss);
        Ok((
            graph,
            PreparedConan {
                lockfile,
                graph: graph_path,
                reused: false,
                metadata,
                cache,
                generated,
            },
            selected_clang,
        ))
    }

    fn profile_inputs(&self, project: &ProjectSpec, with_clang: bool) -> Result<ProfileInputs> {
        Ok(ProfileInputs {
            pins: toolchain::windows()?,
            visual_studio: (project.native
                || project
                    .settings
                    .tool(Tool::VisualStudio, self.root)
                    .is_some())
            .then(|| toolchain::visual_studio(self.root, &project.settings, self.cancellation))
            .transpose()?,
            clang: with_clang
                .then(|| toolchain::clang(self.root, &project.settings, self.cancellation))
                .transpose()?,
        })
    }

    pub(crate) fn export_native_integration(&self) -> Result<()> {
        let bundle = [
            (
                "conanfile.py",
                include_str!("../conan/almond-build/conanfile.py"),
            ),
            ("deps.py", include_str!("../conan/almond-build/deps.py")),
            (
                "toolchain.py",
                include_str!("../conan/almond-build/toolchain.py"),
            ),
            ("xmake.py", include_str!("../conan/almond-build/xmake.py")),
            (
                "almond-conan.lua",
                include_str!("../conan/almond-build/almond-conan.lua"),
            ),
            (
                "bazel_integration.py",
                include_str!("../conan/almond-build/bazel_integration.py"),
            ),
        ];
        let mut hash = blake3::Hasher::new();
        hash_field(&mut hash, self.home.as_os_str().as_encoded_bytes());
        for (name, data) in bundle {
            hash_field(&mut hash, name.as_bytes());
            hash_field(&mut hash, data.as_bytes());
        }
        let fingerprint = hash.finalize().to_hex();
        let directory = self.root.join("build/almond/conan-integration");
        let stamp = directory.join("exported.blake3");
        if fs::read_to_string(&stamp).is_ok_and(|stored| stored == fingerprint.as_str()) {
            return Ok(());
        }
        for (name, data) in bundle {
            write_if_changed(&directory.join(name), data.as_bytes())?;
        }
        self.run(
            [
                OsString::from("export"),
                directory.as_os_str().into(),
                "--no-remote".into(),
            ],
            "conan-export-integration-",
        )?;
        write_if_changed(&stamp, fingerprint.as_bytes())?;
        Ok(())
    }

    pub fn inspect_graph(
        &self,
        project: &ProjectSpec,
        profile_name: &str,
    ) -> Result<(serde_json::Value, PathBuf)> {
        let lockfile = self.root.join("conan.lock");
        if !lockfile.is_file() {
            return Err("conan.lock is missing; use deps lock create".into());
        }
        let resolved = project.resolve_default(Some(profile_name), project.backend)?;
        let configuration = self.profile_inputs(
            project,
            matches!(resolved.configuration.compiler, Compiler::ClangCl),
        )?;
        let input = configuration.for_profile(
            project.native,
            resolved.configuration,
            &resolved.dependencies,
        )?;
        if project.native {
            self.export_native_integration()?;
        }
        self.sync_vendor(None, &sources::snapshot(self.root)?)?;
        let stage = tempfile::tempdir_in(self.stage)?;
        let host = stage.path().join("host.profile");
        let build = stage.path().join("build.profile");
        fs::write(&host, input.host)?;
        fs::write(&build, input.build)?;
        let recipe = if let Some(contents) = input.recipe {
            let recipe = stage.path().join("conanfile.txt");
            fs::write(&recipe, contents)?;
            recipe
        } else {
            native_recipe(self.root)?
        };
        let inspected_graph = stage.path().join("graph.json");
        let mut args = vec![
            OsString::from("graph"),
            "info".into(),
            recipe.into_os_string(),
            "--lockfile".into(),
            lockfile.into_os_string(),
            "--format=json".into(),
            "--out-file".into(),
            inspected_graph.as_os_str().into(),
        ];
        args.extend(profile_arguments(&host, &build));
        self.push_remote(&mut args);
        let output = self.run(args, "conan-graph-info-")?;
        let bytes = fs::read(inspected_graph)?;
        let graph_path = output.stdout.with_file_name("graph.json");
        write_if_changed(&graph_path, &bytes)?;
        let graph: serde_json::Value = serde_json::from_slice(&bytes)?;
        if let Some(error) = graph["graph"].get("error").filter(|error| !error.is_null()) {
            return Err(format!(
                "Conan graph could not be resolved: {error}; graph: {}",
                graph_path.display()
            )
            .into());
        }
        Ok((graph, graph_path))
    }

    pub fn review_lock(
        &self,
        project: &ProjectSpec,
        clean: bool,
        update: Option<&str>,
        vendors: &sources::Snapshot,
    ) -> Result<Vec<u8>> {
        let recipe = if project.native {
            native_recipe(self.root)?
        } else {
            self.root.join("conanfile.py")
        };
        if project.native {
            self.export_native_integration()?;
        }
        self.sync_vendor(None, vendors)?;
        let configuration = self.profile_inputs(
            project,
            project
                .profiles
                .values()
                .any(|profile| matches!(profile.compiler, Compiler::ClangCl)),
        )?;
        let active = self.root.join("conan.lock");
        let temporary = tempfile::tempdir_in(self.stage)?;
        let mut flags = Vec::new();
        if active.try_exists()? && update != Some("*") {
            let seed = if let Some(package) = update {
                let unlocked = temporary.path().join("selected.lock");
                let pattern = format!("{package}/*");
                self.run(
                    [
                        OsStr::new("lock"),
                        OsStr::new("remove"),
                        OsStr::new("--requires"),
                        OsStr::new(&pattern),
                        OsStr::new("--build-requires"),
                        OsStr::new(&pattern),
                        OsStr::new("--lockfile"),
                        active.as_os_str(),
                        OsStr::new("--lockfile-out"),
                        unlocked.as_os_str(),
                    ],
                    "conan-lock-remove-",
                )?;
                unlocked
            } else {
                active
            };
            flags.extend([
                "--lockfile".into(),
                seed.into_os_string(),
                "--lockfile-partial".into(),
            ]);
        } else {
            flags.push("--lockfile=".into());
        }
        if clean {
            flags.push("--lockfile-clean".into());
        }
        self.resolve_lock(configuration.all(project)?, &recipe, &flags, update)
    }

    fn resolve_lock(
        &self,
        inputs: Vec<LockInput>,
        native_recipe: &Path,
        seed: &[OsString],
        update: Option<&str>,
    ) -> Result<Vec<u8>> {
        let candidates = tempfile::tempdir_in(self.stage)?;
        let mut profiles = Vec::new();
        let mut merge = vec![OsString::from("lock"), "merge".into()];
        for (index, contents) in inputs.into_iter().enumerate() {
            let directory = candidates.path().join(format!("{index}"));
            fs::create_dir(&directory)?;
            let host = directory.join("host.profile");
            let build = directory.join("build.profile");
            let lock = directory.join("candidate.lock");
            let recipe = if let Some(contents) = contents.recipe {
                let path = directory.join("conanfile.txt");
                fs::write(&path, contents)?;
                path
            } else {
                native_recipe.to_owned()
            };
            fs::write(&host, contents.host)?;
            fs::write(&build, contents.build)?;
            let mut args = vec![
                "lock".into(),
                "create".into(),
                recipe.as_os_str().into(),
                "--lockfile-out".into(),
                lock.as_os_str().into(),
            ];
            if seed.is_empty() {
                args.push("--lockfile=".into());
            } else {
                args.extend_from_slice(seed);
            }
            if !self.offline
                && let Some(package) = update
            {
                args.push(format!("--update={package}").into());
            }
            args.extend(profile_arguments(&host, &build));
            self.push_remote(&mut args);
            self.run(args, "conan-lock-create-")?;
            merge.extend(["--lockfile".into(), lock.into_os_string()]);
            profiles.push((recipe, host, build));
        }
        let merged = candidates.path().join("merged.lock");
        merge.extend(["--lockfile-out".into(), merged.as_os_str().into()]);
        self.run(merge, "conan-lock-merge-")?;
        for (recipe, host, build) in &profiles {
            let mut args = vec![
                "graph".into(),
                "info".into(),
                recipe.as_os_str().into(),
                "--lockfile".into(),
                merged.as_os_str().into(),
            ];
            args.extend(profile_arguments(host, build));
            self.push_remote(&mut args);
            self.run(args, "conan-lock-check-")?;
        }
        Ok(fs::read(merged)?)
    }

    fn input_categories(
        &self,
        files: &[&Path],
        planned: &BTreeMap<PathBuf, Vec<u8>>,
        project: &ProjectSpec,
    ) -> Result<BTreeMap<String, String>> {
        let mut categories = BTreeMap::new();
        let mut add = |name, bytes: &[u8]| {
            categories.insert(name, blake3::hash(bytes).to_hex().to_string());
        };
        add("generator".into(), include_bytes!("conan.rs"));
        add(
            "toolchain".into(),
            include_bytes!("../resources/config/windows-tools.json"),
        );
        add(
            "conan-path".into(),
            self.executable.as_os_str().as_encoded_bytes(),
        );
        add("conan-executable".into(), &fs::read(&self.executable)?);
        add(
            "conan-home".into(),
            self.home.as_os_str().as_encoded_bytes(),
        );
        add(
            "remote-policy".into(),
            &serde_json::to_vec(&(self.offline, &self.remote))?,
        );
        for path in files {
            let name = path
                .file_name()
                .ok_or("prepared input needs a name")?
                .to_string_lossy();
            let contents;
            let bytes = if let Some(bytes) = planned.get(*path) {
                bytes
            } else {
                contents = fs::read(path)?;
                &contents
            };
            add(format!("file:{name}"), bytes);
        }
        for name in relevant_environment(project) {
            let value = std::env::var_os(name);
            let mut input = blake3::Hasher::new();
            input.update(&[u8::from(value.is_some())]);
            if let Some(value) = value {
                input.update(value.as_encoded_bytes());
            }
            categories.insert(
                format!("environment:{name}"),
                input.finalize().to_hex().to_string(),
            );
        }
        categories.insert(
            "vendor-and-editable-sources".into(),
            sources::snapshot(self.root)?.key,
        );
        for name in HOME_INPUT_FILES {
            let path = self.home.join(name);
            if path.try_exists()? {
                categories.insert(
                    format!("conan-home:{name}"),
                    blake3::hash(&fs::read(path)?).to_hex().to_string(),
                );
            }
        }
        Ok(categories)
    }

    fn push_remote(&self, args: &mut Vec<OsString>) {
        if self.offline {
            args.push("--no-remote".into());
        } else if let Some(remote) = &self.remote {
            args.push(format!("--remote={remote}").into());
        }
    }

    pub(crate) fn run(
        &self,
        args: impl IntoIterator<Item = impl Into<OsString>>,
        label: &str,
    ) -> Result<CommandOutput> {
        let mut arguments: Vec<OsString> = args.into_iter().map(Into::into).collect();
        arguments.extend(["-cc".into(), "core:non_interactive=True".into()]);
        let spec = CommandSpec {
            executable: self.executable.clone(),
            directory: self.root.into(),
            args: arguments,
            timeout: Duration::from_secs(900),
            environment: BTreeMap::from([(
                "CONAN_HOME".into(),
                Some(self.home.as_os_str().into()),
            )]),
        };
        Ok(spec
            .run(
                &self.root.join("build/almond/logs"),
                label,
                self.cancellation,
            )?
            .require_success(&spec.executable)?)
    }
}

fn relevant_environment(project: &ProjectSpec) -> impl Iterator<Item = &str> {
    project
        .environment_inputs
        .iter()
        .map(String::as_str)
        .chain(["PATH", "CC", "CXX", "CONAN_DEFAULT_PROFILE"])
}

impl Graph {
    pub fn write_bazel_packages(&self, metadata: &Path, destination: &Path) -> Result<()> {
        #[derive(Serialize)]
        struct Package<'a> {
            package_folder: &'a Path,
            build_file: PathBuf,
        }
        let mut packages = BTreeMap::new();
        for node in self.nodes.values() {
            let (Some(name), Some(package_folder)) = (&node.name, &node.package_folder) else {
                continue;
            };
            if node.context != "host" {
                continue;
            }
            let repository = node
                .cpp_info
                .as_ref()
                .and_then(|components| components.get("root"))
                .and_then(|root| root.properties.as_ref())
                .and_then(|properties| properties.get("bazel_repository_name"))
                .and_then(serde_json::Value::as_str)
                .unwrap_or(name);
            if repository.is_empty()
                || !repository
                    .bytes()
                    .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.'))
                || matches!(repository, "." | "..")
            {
                return Err(format!("invalid Bazel repository name {repository:?}").into());
            }
            let build_file = metadata.join(repository).join("BUILD.rules_cc.bazel");
            if !build_file.is_file() {
                continue;
            }
            if packages
                .insert(
                    repository,
                    Package {
                        package_folder,
                        build_file,
                    },
                )
                .is_some()
            {
                return Err(format!("duplicate Bazel repository {repository:?}").into());
            }
        }
        write_if_changed(destination, &serde_json::to_vec_pretty(&packages)?)?;
        Ok(())
    }

    pub fn runtime_directories(&self) -> impl Iterator<Item = &Path> {
        self.nodes
            .values()
            .filter(|node| node.context == "host" && node.package_folder.is_some())
            .flat_map(|node| {
                node.cpp_info
                    .iter()
                    .flat_map(|components| components.values())
            })
            .flat_map(|component| component.bindirs.iter().flatten().map(Path::new))
            .filter(|path| path.is_dir())
    }

    pub fn describe(&self) -> crate::deps::DependencyGraph {
        use crate::deps::{ConanIdentity, DependencyEdge, DependencyGraph, DependencyNode};
        let mut graph = DependencyGraph::default();
        for (id, node) in &self.nodes {
            let id = format!("conan:{id}");
            let consumer = node.recipe.as_deref() == Some("Consumer");
            graph.nodes.insert(
                id.clone(),
                DependencyNode {
                    name: node
                        .name
                        .clone()
                        .or_else(|| node.reference.clone())
                        .unwrap_or_else(|| id.clone()),
                    reference: node.reference.clone(),
                    kind: if consumer { "consumer" } else { "conan" },
                    context: Some(node.context.clone()),
                    recipe: node.recipe.clone(),
                    components: node
                        .cpp_info
                        .iter()
                        .flat_map(|info| info.keys())
                        .filter(|key| *key != "root")
                        .cloned()
                        .collect(),
                    conan: (!consumer).then(|| ConanIdentity {
                        version: node.version.clone(),
                        recipe_revision: node.rrev.clone(),
                        package_id: node.package_id.clone(),
                        package_revision: node.prev.clone(),
                        vendor: node.vendor,
                        editable: node.recipe.as_deref() == Some("Editable")
                            || node.binary.as_deref() == Some("Editable"),
                        workspace_source: None,
                        git_revision: None,
                    }),
                },
            );
            if consumer {
                graph.edges.push(DependencyEdge::plain(
                    "workspace".to_owned(),
                    id.clone(),
                    "resolves",
                ));
            }
            for (dependency, edge) in &node.dependencies {
                if edge.skip || !self.nodes.contains_key(dependency) {
                    continue;
                }
                let mut connection = DependencyEdge::plain(
                    id.clone(),
                    format!("conan:{dependency}"),
                    if edge.build { "tool" } else { "requirement" },
                );
                connection.direct = Some(edge.direct);
                connection.headers = Some(edge.headers);
                connection.libs = Some(edge.libs);
                connection.runtime = Some(edge.run);
                graph.edges.push(connection);
            }
        }
        graph
    }

    fn read(path: &Path) -> Result<Self> {
        let report: Report = serde_json::from_reader(BufReader::new(File::open(path)?))?;
        Ok(report.graph)
    }

    fn packages_present(&self) -> bool {
        self.nodes
            .values()
            .filter_map(|node| node.package_folder.as_ref())
            .all(|folder| folder.is_dir())
    }

    pub fn usage(&self, package: &str, binding: &Binding) -> Result<Vec<&CppInfo>> {
        let consumer = self
            .nodes
            .values()
            .find(|node| node.recipe.as_deref() == Some("Consumer"))
            .ok_or("Conan graph has no consumer")?;
        let (id, _) = self.host_dependency(consumer, package, true)?;
        let component = binding
            .component
            .strip_prefix(&format!("{package}::"))
            .unwrap_or(&binding.component);
        let mut visited = BTreeSet::new();
        let mut result = Vec::new();
        self.component_usage(id, component, &mut visited, &mut result)?;
        Ok(result)
    }

    fn host_dependency(&self, from: &Node, package: &str, direct: bool) -> Result<(&str, &Node)> {
        let mut found = self.nodes.iter().filter(|(id, node)| {
            node.name.as_deref() == Some(package)
                && node.context == "host"
                && from
                    .dependencies
                    .get(*id)
                    .is_some_and(|edge| !edge.build && !edge.skip && (!direct || edge.direct))
        });
        let (id, node) = found.next().ok_or_else(|| {
            format!(
                "Conan host dependency {package:?} is missing from {:?}",
                from.reference
            )
        })?;
        if found.next().is_some() {
            return Err(
                format!("Conan reference {package:?} resolves to more than one host node").into(),
            );
        }
        Ok((id.as_str(), node))
    }

    fn component_usage<'a>(
        &'a self,
        id: &str,
        component: &str,
        visited: &mut BTreeSet<(String, String)>,
        result: &mut Vec<&'a CppInfo>,
    ) -> Result<()> {
        let node = &self.nodes[id];
        let components = node
            .cpp_info
            .as_ref()
            .ok_or_else(|| format!("No C++ information for {:?}", node.reference))?;
        if !visited.insert((id.to_owned(), component.to_owned())) {
            return Ok(());
        }
        let row = components
            .get(component)
            .ok_or_else(|| format!("Unknown Conan component {:?}::{component}", node.reference))?;
        result.push(row);
        for requirement in row.requires.as_deref().unwrap_or_default() {
            if let Some((package, target)) = requirement.split_once("::") {
                let (dependency, dep_node) = self.host_dependency(node, package, false)?;
                let component = if dep_node
                    .cpp_info
                    .as_ref()
                    .is_some_and(|entries| entries.contains_key(target))
                {
                    target
                } else if package == target {
                    "root"
                } else {
                    target
                };
                self.component_usage(dependency, component, visited, result)?;
            } else {
                self.component_usage(id, requirement, visited, result)?;
            }
        }
        if component == "root" {
            for name in components.keys().filter(|name| name.as_str() != "root") {
                self.component_usage(id, name, visited, result)?;
            }
        }
        Ok(())
    }
}

fn native_recipe(root: &Path) -> Result<PathBuf> {
    ["conanfile.py", "conanfile.txt"]
        .into_iter()
        .map(|name| root.join(name))
        .find(|path| path.is_file())
        .ok_or_else(|| "a native workspace needs its existing conanfile.py or conanfile.txt".into())
}

fn hash_field(input: &mut blake3::Hasher, bytes: &[u8]) {
    input.update(&(bytes.len() as u64).to_le_bytes());
    input.update(bytes);
}

fn recipe_text(dependencies: &Dependencies) -> String {
    let mut recipe = String::new();
    for (heading, requirements) in [
        ("requires", &dependencies.host),
        ("tool_requires", &dependencies.build),
    ] {
        if requirements.is_empty() {
            continue;
        }
        recipe.push_str(&format!("[{heading}]\n"));
        for requirement in requirements {
            recipe.push_str(&requirement.reference);
            recipe.push('\n');
        }
        recipe.push('\n');
    }
    recipe.push_str("[generators]\nVirtualBuildEnv\nVirtualRunEnv\n");
    recipe
}

fn profile_text(
    profile: &Profile,
    pins: &WindowsTools,
    clang: Option<&Clang>,
    visual_studio: Option<&VisualStudio>,
    requirements: &[Requirement],
    options: &BTreeMap<String, String>,
) -> Result<String> {
    let minor: u32 = pins
        .msvc_toolset
        .split('.')
        .nth(1)
        .ok_or("invalid configured MSVC toolset version")?
        .parse()?;
    let mut data = BTreeMap::from([
        ("arch".to_owned(), "x86_64".to_owned()),
        ("os".to_owned(), "Windows".to_owned()),
        ("compiler".to_owned(), "msvc".to_owned()),
        ("compiler.version".to_owned(), format!("19{}", minor / 10)),
    ]);
    let clang_driver = match profile.compiler {
        Compiler::Msvc => {
            data.insert("compiler.update".into(), (minor % 10).to_string());
            None
        }
        Compiler::ClangCl => {
            let clang = clang.ok_or("LLVM compiler probe missing")?;
            data.remove("compiler.update");
            data.insert("compiler".into(), "clang".into());
            data.insert(
                "compiler.version".into(),
                clang
                    .version
                    .split('.')
                    .next()
                    .ok_or("clang-cl version missing")?
                    .to_owned(),
            );
            data.insert(
                "compiler.runtime_version".into(),
                format!("v14{}", minor / 10),
            );
            Some(
                clang
                    .driver
                    .to_str()
                    .ok_or("clang-cl profile requires a UTF-8 executable path")?
                    .replace('\\', "/"),
            )
        }
    };
    let mode = match profile.mode {
        Mode::Debug => "Debug",
        Mode::Release => "Release",
        Mode::ReleaseDebugInfo => "RelWithDebInfo",
    };
    let runtime = if matches!(profile.runtime, Some(crate::model::Runtime::Static)) {
        "static"
    } else {
        "dynamic"
    };
    data.extend([
        ("build_type".into(), mode.into()),
        ("compiler.cppstd".into(), profile.cppstd.to_string()),
        ("compiler.runtime".into(), runtime.into()),
        (
            "compiler.runtime_type".into(),
            if matches!(profile.mode, Mode::Debug) {
                "Debug"
            } else {
                "Release"
            }
            .into(),
        ),
    ]);
    let mut text = String::from("[settings]\n");
    for (key, value) in data {
        text.push_str(&format!("{key}={value}\n"));
    }
    text.push_str(&format!(
        "\n[conf]\ntools.microsoft:winsdk_version={}\n",
        pins.sdk_version
    ));
    if let Some(driver) = clang_driver {
        let drivers = serde_json::json!({"c": driver, "cpp": driver});
        text.push_str(&format!("tools.build:compiler_executables={drivers}\n"));
    }
    if let Some(visual_studio) = visual_studio {
        if matches!(profile.compiler, Compiler::Msvc) {
            let driver = visual_studio
                .driver
                .to_str()
                .ok_or("MSVC requires a UTF-8 executable path in Conan")?
                .replace('\\', "/");
            text.push_str(&format!(
                "tools.build:compiler_executables={}\n",
                serde_json::json!({"c": driver, "cpp": driver})
            ));
        }
        let installation = visual_studio
            .installation
            .to_str()
            .ok_or("Visual Studio requires a UTF-8 installation path in Conan")?
            .replace('\\', "/");
        text.push_str(&format!("tools.microsoft.msbuild:installation_path={installation}\nuser.almond:msvc_toolset={}\n", pins.msvc_toolset));
    }
    if !options.is_empty() || requirements.iter().any(|row| !row.options.is_empty()) {
        text.push_str("\n[options]\n");
        for (name, value) in options {
            if !name.contains(':')
                || name.contains(['\n', '\r', '\0', '='])
                || value.contains(['\n', '\r', '\0'])
            {
                return Err(format!("invalid Conan option {name:?}").into());
            }
            text.push_str(&format!("{name}={value}\n"));
        }
        for row in requirements {
            let (package, _) = row
                .reference
                .split_once('/')
                .ok_or("invalid Conan reference")?;
            for (name, value) in &row.options {
                text.push_str(&format!("{package}/*:{name}={value}\n"));
            }
        }
    }
    Ok(text)
}

fn add_host_conf(profile: &mut String, conf: &str) {
    let offset = profile.find("\n[options]\n").unwrap_or(profile.len());
    profile.insert_str(offset, conf);
}

fn native_metadata(destination: &Path, backend: Backend) -> Result<PathBuf> {
    let (marker, required): (&str, &[&str]) = match backend {
        Backend::Xmake => (
            "almond-toolchain.json",
            &["almond-deps.json", "almond-conan.lua", "conanbuild.bat"],
        ),
        Backend::Bazel => ("almond-bazel.json", &[]),
    };
    let mut found = None;
    for path in walkdir::WalkDir::new(destination).max_depth(12) {
        let path = path?;
        if path.file_type().is_file() && path.file_name() == marker {
            let directory = path
                .path()
                .parent()
                .ok_or("invalid directory for native Conan metadata")?;
            if found.replace(directory.to_owned()).is_some() {
                return Err("multiple native Conan toolchain receipts were generated".into());
            }
            for name in required {
                if !directory.join(name).is_file() {
                    return Err(format!("native Conan metadata is missing {name}").into());
                }
            }
        }
    }
    found.ok_or_else(|| format!("the native recipe did not generate {marker}").into())
}

fn profile_arguments(host: &Path, build: &Path) -> [OsString; 4] {
    [
        "-pr:h".into(),
        host.as_os_str().into(),
        "-pr:b".into(),
        build.as_os_str().into(),
    ]
}
