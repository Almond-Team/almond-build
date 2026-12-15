mod baseline;
mod bazel;
mod cache;
#[cfg(windows)]
mod debug;
pub(crate) mod diagnostics;
mod external;
mod msbuild;
mod rider;
mod select;
mod sln;
mod solution;
#[cfg(test)]
mod solution_tests;
#[cfg(windows)]
pub mod visual_studio;
pub mod watch;

use crate::build;
use crate::conan::{Conan, PackageBuild, PreparedConan};
use crate::model::{Backend, Launch, ProjectSpec, TargetKind};
use crate::process::Cancellation;
use crate::project_files::{ItemKind, add_filters, collect_files};
use crate::settings::{Tool, ToolPaths};
use crate::storage::{self, workspace_directory, write_if_changed};
use crate::xmake::{NativeTarget, Xmake};
use clap::{Args, Subcommand, ValueEnum};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Instant;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Subcommand)]
pub enum Command {
    /// Create a solution or update its Almond records, preserving IDE sections in .sln.
    /// Prepare dependencies without building project targets.
    Generate(Generate),
    /// Create or update Almond records, preserve IDE sections in .sln and open the solution.
    /// Prepare dependencies without building project targets.
    Open {
        #[command(flatten)]
        options: Generate,
        /// Select the IDE executable explicitly, relative to the workspace or absolute.
        #[arg(long)]
        executable: Option<PathBuf>,
    },
    /// Build and run the saved launch with its arguments, directory and environment.
    Run(SolutionRun),
    /// Build the saved launch with its environment and attach the native debugger before execution.
    Debug {
        #[arg(value_enum)]
        editor: Editor,
        #[command(flatten)]
        options: SolutionRun,
        /// Select the IDE executable explicitly, relative to the workspace or absolute.
        #[arg(long)]
        executable: Option<PathBuf>,
    },
    /// Update Almond records of an existing .sln, preserving IDE sections. Reuse the saved
    /// dependency policy without building project targets. Use ide generate to create a solution.
    #[command(after_help = "Example: almond ide refresh --request <id-from-export>")]
    Refresh {
        /// Select a saved request. Defaults to the most recently exported solution.
        #[arg(long)]
        request: Option<String>,
        #[command(flatten)]
        msbuild_flags: MsbuildFlags,
    },
    /// Watch inputs and update Almond records of an existing .sln, preserving IDE sections.
    /// Reuse saved dependency policy without building project targets. Create it with ide generate.
    #[command(after_help = "Example: almond ide watch --request <id-from-export>")]
    Watch {
        /// Select a saved request. Defaults to the most recently exported solution.
        #[arg(long)]
        request: Option<String>,
    },
}

#[derive(Args)]
pub struct SolutionRun {
    /// An exported .sln or .slnx using --launch, relative to the workspace or absolute.
    #[arg(long)]
    solution: PathBuf,
    /// Use a profile present in the solution. Defaults to its saved or workspace default profile.
    #[arg(long)]
    profile: Option<String>,
    /// Disable Conan remotes. Local builds still require sources and tools.
    #[arg(long)]
    offline: bool,
    #[command(flatten)]
    packages: PackageBuild,
}

#[derive(Args, Clone, Deserialize, Serialize)]
#[command(after_help = "Examples:
  almond ide generate visual-studio --targets editor assets
  almond ide generate rider --target-query \"kind=executable,group=Tools/**\"")]
pub struct Generate {
    ide: Editor,
    /// Override the workspace backend with another enabled backend.
    #[arg(long)]
    pub(crate) backend: Option<Backend>,
    /// Override a declared option for the exported configurations.
    #[arg(long = "option", value_name = "NAME=VALUE")]
    #[serde(default)]
    pub(crate) overrides: Vec<String>,
    /// Export one profile. Defaults to all profiles with the workspace default for launch.
    #[arg(long)]
    profile: Option<String>,
    /// Override local and project solution directories, relative to the workspace.
    #[arg(long)]
    solution_dir: Option<PathBuf>,
    /// Select the format. Defaults to slnx for Visual Studio and sln for Rider.
    #[arg(long)]
    solution_format: Option<Format>,
    #[command(flatten)]
    #[serde(skip)]
    msbuild_flags: MsbuildFlags,
    #[arg(skip)]
    #[serde(default, skip_serializing_if = "Option::is_none")]
    msbuild_mode: Option<MsbuildMode>,
    /// Disable Conan remotes. Local builds still require sources and tools.
    #[arg(long)]
    pub(crate) offline: bool,
    #[command(flatten)]
    #[serde(flatten)]
    pub(crate) packages: PackageBuild,
    #[arg(skip = 2)]
    #[serde(default)]
    request_version: u8,
    /// Also export the compilation database. Uses the selected or default profile.
    #[arg(long)]
    database: Option<PathBuf>,
    /// Save a named launch and its environment for Run and Debug.
    #[arg(long)]
    launch: Option<String>,
    /// Include these exact targets and their dependencies. Defaults to all targets.
    #[arg(long, num_args = 1.., value_name = "TARGET", conflicts_with = "target_query")]
    #[serde(default)]
    targets: Vec<String>,
    /// Select targets by comma-separated name, kind, or group criteria (key=pattern).
    #[arg(long, value_name = "QUERY")]
    #[serde(default)]
    target_query: Option<String>,
    #[arg(skip)]
    #[serde(default)]
    cli_tools: Box<ToolPaths>,
}

impl Generate {
    fn effective_msbuild_mode(&self) -> MsbuildMode {
        self.msbuild_flags
            .mode()
            .or(self.msbuild_mode)
            .unwrap_or(match self.ide {
                Editor::Rider => MsbuildMode::Builtin,
                Editor::VisualStudio => MsbuildMode::Native,
            })
    }
}

#[derive(Args, Clone, Default)]
#[group(skip)]
pub struct MsbuildFlags {
    /// Add fallback C++ imports for Rider's bundled MSBuild. Default for new Rider exports.
    #[arg(long, conflicts_with = "native_msbuild")]
    builtin_msbuild: bool,
    /// Let the IDE's MSBuild resolve C++ imports. Default for new Visual Studio exports.
    #[arg(long)]
    native_msbuild: bool,
}

impl MsbuildFlags {
    fn mode(&self) -> Option<MsbuildMode> {
        if self.builtin_msbuild {
            Some(MsbuildMode::Builtin)
        } else if self.native_msbuild {
            Some(MsbuildMode::Native)
        } else {
            None
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "kebab-case")]
enum MsbuildMode {
    Builtin,
    Native,
}

#[derive(Clone, Copy, Deserialize, Serialize, ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum Editor {
    VisualStudio,
    Rider,
}

#[derive(Clone)]
pub struct Debugger {
    #[cfg(windows)]
    editor: Editor,
    #[cfg(windows)]
    program: PathBuf,
    #[cfg(windows)]
    solution: PathBuf,
}

#[derive(Clone, Copy, Deserialize, Serialize, ValueEnum)]
#[serde(rename_all = "kebab-case")]
enum Format {
    Sln,
    Slnx,
}

#[derive(Deserialize, Serialize)]
pub struct Report {
    solution: PathBuf,
    profiles: BTreeMap<String, PreparedConan>,
    changed_outputs: usize,
    timing_ms: Timing,
    cache: String,
    request: String,
    refresh_project: PathBuf,
    project_files: BTreeMap<String, PathBuf>,
    selected_targets: BTreeSet<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    compilation_database: Option<PathBuf>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    msbuild: Option<PathBuf>,
    msbuild_mode: MsbuildMode,
    #[serde(skip_serializing_if = "Option::is_none")]
    vc_targets_path: Option<PathBuf>,
}

#[derive(Deserialize, Serialize)]
struct Timing {
    files: u128,
    metadata: u128,
    render_and_publish: u128,
}

struct Export<'a> {
    root: &'a Path,
    name: &'a str,
    backend: Backend,
    options: &'a [String],
    profiles: Vec<&'a str>,
    profile_labels: BTreeMap<&'a str, &'a str>,
    cpp_standards: BTreeMap<&'a str, u16>,
    projects: Vec<Projection<'a>>,
    items: BTreeSet<PathBuf>,
    directory: PathBuf,
    executable: PathBuf,
    offline: bool,
    build_missing: bool,
    tools: BTreeMap<&'static str, PathBuf>,
    cli_tools: &'a ToolPaths,
    vc_targets_path: Option<&'a Path>,
    launch: Option<&'a Launch>,
    runtime_directories: BTreeMap<&'a str, Vec<PathBuf>>,
}

struct Projection<'a> {
    name: String,
    kind: TargetKind,
    dependencies: BTreeSet<String>,
    path: PathBuf,
    guid: String,
    files: BTreeMap<PathBuf, ItemKind>,
    filters: BTreeSet<PathBuf>,
    settings: BTreeMap<&'a str, IntelliSense>,
    artifacts: BTreeMap<&'a str, Artifact>,
    refresh_request: Option<String>,
    group: Option<String>,
    build_override: Option<bool>,
    external: Option<external::Configurations>,
}

struct Artifact {
    output: PathBuf,
    rundir: PathBuf,
    environment: BTreeMap<String, String>,
}

#[derive(Default)]
struct IntelliSense {
    includes: BTreeSet<String>,
    defines: BTreeSet<String>,
}

pub fn execute(root: &Path, project: &mut ProjectSpec, command: Command) -> Result<Report> {
    let cancellation = Cancellation::from_console()?;
    if let Command::Open {
        options,
        executable,
    } = command
    {
        let editor = options.ide;
        let result = generate(root, project, Command::Generate(options), &cancellation)?;
        let program = editor_path(
            root,
            &project.settings,
            editor,
            executable.as_deref(),
            &cancellation,
        )?;
        crate::process::editor_command(&program)
            .arg(&result.solution)
            .current_dir(
                result
                    .solution
                    .parent()
                    .ok_or("solution has no directory")?,
            )
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .spawn()?;
        Ok(result)
    } else {
        generate(root, project, command, &cancellation)
    }
}

fn editor_path(
    root: &Path,
    settings: &crate::settings::Settings,
    editor: Editor,
    executable: Option<&Path>,
    cancellation: &Cancellation,
) -> Result<PathBuf> {
    if let Some(executable) = executable {
        return Ok(crate::process::find_executable(
            root.join(executable).as_os_str(),
            root,
        )?);
    }
    match editor {
        Editor::VisualStudio => {
            let studio = crate::toolchain::visual_studio(root, settings, cancellation)?;
            Ok(crate::process::find_executable(
                studio
                    .installation
                    .join("Common7/IDE/devenv.exe")
                    .as_os_str(),
                root,
            )?)
        }
        Editor::Rider => Ok(
            crate::process::find_executable(std::ffi::OsStr::new("rider64"), root).or_else(
                |_| crate::process::find_executable(std::ffi::OsStr::new("rider"), root),
            )?,
        ),
    }
}

pub fn run(
    root: &Path,
    project: &mut ProjectSpec,
    options: SolutionRun,
    debug: Option<(Editor, Option<PathBuf>)>,
) -> Result<serde_json::Value> {
    let requested = root.join(options.solution);
    let solution = dunce::canonicalize(&requested).map_err(|why| {
        crate::output::diagnostic::context(
            format!("open solution {}", requested.display()),
            why.into(),
        )
    })?;
    let relative = solution
        .strip_prefix(root)
        .map_err(|_| "choose a solution exported in the current workspace")?;
    let id = request_id(relative)?;
    let saved = match saved_request(root, Some(id.clone())) {
        Ok(request) => request,
        Err(error)
            if crate::output::diagnostic::find::<std::io::Error>(error.as_ref())
                .is_some_and(|error| error.kind() == std::io::ErrorKind::NotFound) =>
        {
            let old = blake3::hash(relative.as_os_str().as_encoded_bytes())
                .to_hex()
                .to_string();
            if old == id {
                return Err(error);
            }
            saved_request(root, Some(old))?
        }
        Err(error) => return Err(error),
    };
    let launch = saved
        .launch
        .clone()
        .ok_or("generate this solution with --launch before running it")?;
    if let (Some(exported), Some(requested)) = (&saved.profile, &options.profile)
        && exported != requested
    {
        return Err(format!("the solution only exports profile {exported:?}").into());
    }
    let profile = options
        .profile
        .or_else(|| saved.profile.clone())
        .unwrap_or_else(|| project.default_profile.clone());
    project.settings.cli = project
        .settings
        .cli
        .fallback(saved.cli_tools.as_ref().clone());
    let mut build =
        build::Options::from_ide(&saved, profile, launch, options.offline, options.packages);
    if let Some((editor, executable)) = debug {
        #[cfg(not(windows))]
        {
            let _ = (editor, executable);
            return Err("native IDE attachment requires Windows".into());
        }
        #[cfg(windows)]
        {
            let cancellation = Cancellation::default();
            let program = editor_path(
                root,
                &project.settings,
                editor,
                executable.as_deref(),
                &cancellation,
            )?;
            build.debugger = Some(Debugger {
                editor,
                program,
                solution: solution.clone(),
            });
        }
    }
    let result = build::execute(root, project, build::Command::Run(build))?;
    Ok(serde_json::json!({"solution": solution, "launch": result}))
}

fn saved_request_id(root: &Path, request: Option<String>) -> Result<String> {
    let id = match request {
        Some(id) => id,
        None => {
            let latest = root.join("build/rider/almond/requests/latest");
            read_saved(root, &latest).map_err(|error| {
                format!(
                    "there is no saved solution request at {}: {error}",
                    latest.display()
                )
            })?
        }
    };
    let id = id.trim();
    if id.len() != 64 || !id.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err("invalid solution request identifier".into());
    }
    Ok(id.to_owned())
}

fn saved_request(root: &Path, request: Option<String>) -> Result<Generate> {
    let id = saved_request_id(root, request)?;
    let path = root.join(format!("build/rider/almond/requests/{id}.json"));
    let text = read_saved(root, &path).map_err(|why| {
        crate::output::diagnostic::context(
            format!("read saved solution request {}", path.display()),
            why.into(),
        )
    })?;
    let mut saved: Generate = serde_json::from_str(&text)
        .map_err(|why| format!("invalid solution request {}: {why}", path.display()))?;
    if saved.request_version > 2 || saved.packages.build_missing && saved.packages.no_build_missing
    {
        return Err(format!(
            "invalid version or conflicting build policies in {}",
            path.display()
        )
        .into());
    }
    saved.request_version = 2;
    Ok(saved)
}

fn recover_exports(root: &Path) -> Result<()> {
    for backend in ["xmake", "bazel"] {
        storage::recover(
            root,
            &root
                .join("build/rider")
                .join(backend)
                .join("almond/inventory.json"),
        )?;
    }
    Ok(())
}

fn generate(
    root: &Path,
    project: &mut ProjectSpec,
    command: Command,
    cancellation: &Cancellation,
) -> Result<Report> {
    let updating = matches!(command, Command::Refresh { .. });
    let _lock = build::workspace_lock(root, cancellation)?;
    recover_exports(root)?;
    let requests = workspace_directory(root, Path::new("build/rider/almond/requests"))?;
    let latest = requests.join("latest");
    let mut options = match command {
        Command::Generate(options) => options,
        Command::Refresh {
            request,
            msbuild_flags,
        } => {
            let mut saved = saved_request(root, request)?;
            saved.msbuild_flags = msbuild_flags;
            saved
        }
        Command::Watch { .. } | Command::Open { .. } | Command::Run(_) | Command::Debug { .. } => {
            unreachable!("workspace operation runs before single exports")
        }
    };
    let msbuild_mode = options.effective_msbuild_mode();
    options.msbuild_mode = Some(msbuild_mode);
    if let Some(backend) = options.backend {
        if !project.backends.contains(&backend) {
            return Err("the requested backend is not enabled for this workspace".into());
        }
        project.backend = backend;
    }
    options.backend = Some(project.backend);
    project.cli_options = project.parse_options(&options.overrides)?;
    let generated = root.join(match project.backend {
        Backend::Xmake => "build/rider/xmake/almond",
        Backend::Bazel => "build/rider/bazel/almond",
    });
    *options.cli_tools = project
        .settings
        .cli
        .fallback(std::mem::take(&mut *options.cli_tools));
    project.settings.cli = options.cli_tools.as_ref().clone();
    let configured_directory = project
        .settings
        .local
        .ide
        .solution_dir
        .as_deref()
        .or_else(|| project.solution_directory.as_deref().map(Path::new));
    let directory = dunce::canonicalize(workspace_directory(
        root,
        options
            .solution_dir
            .as_deref()
            .or(configured_directory)
            .unwrap_or(&generated),
    )?)?;
    options.solution_dir = Some(directory.strip_prefix(root)?.to_owned());
    let solution_format = options.solution_format.unwrap_or(match options.ide {
        Editor::VisualStudio => Format::Slnx,
        Editor::Rider => Format::Sln,
    });
    options.solution_format = Some(solution_format);
    let extension = match solution_format {
        Format::Sln => "sln",
        Format::Slnx => "slnx",
    };
    let solution = directory.join(format!("{}.{extension}", project.name));
    let request = request_id(solution.strip_prefix(root)?)?;
    let inventory = generated.join("inventory.json");
    let baseline = matches!(solution_format, Format::Sln)
        .then(|| baseline::Baseline::load(root, &inventory, &solution, updating))
        .transpose()?;
    let profiles = if let Some(name) = options.profile.as_deref() {
        vec![project.profile(Some(name))?.0]
    } else {
        project.profiles.keys().map(String::as_str).collect()
    };
    let selector = select::Selection::parse(&options.targets, options.target_query.as_deref())?;
    let response_path = requests.join(format!("{request}.receipt.json"));
    let cache_started = Instant::now();
    let visual_studio = cfg!(windows)
        .then(|| crate::toolchain::visual_studio(root, &project.settings, cancellation))
        .transpose()?;
    let msbuild = visual_studio
        .as_ref()
        .map(crate::toolchain::VisualStudio::require_msbuild)
        .transpose()?;
    let vc_targets = match (&visual_studio, &msbuild, msbuild_mode) {
        (Some(studio), Some(executable), MsbuildMode::Builtin) => {
            Some(msbuild::probe_vc_targets(root, executable, cancellation).map_err(|error| {
                crate::output::diagnostic::context(
                    format!(
                        "C++ imports for Visual Studio at {}. Check Desktop development with C++ in Visual Studio Installer or select an installation with --vs-root",
                        studio.installation.display()
                    ),
                    error,
                )
            })?)
        }
        _ => None,
    };
    let vc_fingerprint = vc_targets.as_ref().map(|targets| targets.fingerprint);
    let toolchain = visual_studio
        .as_ref()
        .map(|studio| studio.fingerprint(msbuild.as_deref()))
        .transpose()?;
    let input_key = cache::key(
        root,
        project,
        &options,
        &profiles,
        toolchain.as_deref(),
        vc_fingerprint,
    )?;
    let pending_key = if input_key.is_none() && !project.native {
        Some(watch::fingerprint(root, project, &options, false)?)
    } else {
        None
    };
    if let Some(key) = &input_key
        && let Some(mut report) = cache::load(root, &response_path, key, baseline.as_ref())?
    {
        write_if_changed(&latest, request.as_bytes())?;
        report.timing_ms.files = cache_started.elapsed().as_millis();
        return Ok(report);
    }
    let mut view = serde_json::to_vec(&(
        &options.profile,
        &options.launch,
        options.offline,
        &options.cli_tools,
        &options.overrides,
    ))?;
    // Retain existing project paths for legacy exports with the default policy.
    if !options.packages.enabled() {
        view.extend_from_slice(b"--no-build-missing");
    }
    if msbuild_mode == MsbuildMode::Builtin {
        view.extend_from_slice(b"--builtin-msbuild");
    }
    let project_directory = generated
        .join("views")
        .join(blake3::hash(&view).to_hex().as_str());
    let start = Instant::now();
    let mut projects = project
        .targets
        .iter()
        .map(|(name, target)| -> Result<_> {
            Ok(Projection {
                name: name.clone(),
                kind: target.kind.ok_or("unvalidated target")?,
                dependencies: BTreeSet::new(),
                files: BTreeMap::new(),
                filters: BTreeSet::new(),
                settings: BTreeMap::new(),
                artifacts: BTreeMap::new(),
                refresh_request: None,
                group: target.ide_group.clone(),
                build_override: target.ide_build,
                external: None,
                path: project_directory
                    .join(format!("target-{name}"))
                    .join(format!("{name}.vcxproj")),
                guid: project
                    .project_guids
                    .get(name)
                    .cloned()
                    .unwrap_or_else(|| identifier(&[project.name.as_str(), name])),
            })
        })
        .collect::<Result<Vec<_>>>()?;
    let mut files_ms = start.elapsed().as_millis();
    let start = Instant::now();
    let mut preparations = BTreeMap::new();
    let mut runtime_directories: BTreeMap<&str, Vec<PathBuf>> = BTreeMap::new();
    let mut cpp_standards = BTreeMap::new();
    let mut database = None;
    let mut generated_bazel_headers = bazel::GeneratedHeaders::new();
    let database_profile = options
        .profile
        .as_deref()
        .unwrap_or(&project.default_profile);
    let mut tools = BTreeMap::new();
    if project.backend == Backend::Xmake {
        let xmake = project
            .settings
            .tool(Tool::Xmake, root)
            .expect("Xmake default")
            .value;
        tools.insert(
            "ALMOND_XMAKE_PATH",
            crate::process::find_executable(xmake.as_os_str(), root)?,
        );
    }
    if let Some(path) = project.settings.tool(Tool::VisualStudio, root) {
        tools.insert("ALMOND_VS_ROOT", path.value);
    }
    for &profile in &profiles {
        let metadata_error = |why| {
            crate::output::diagnostic::context(format!("IDE metadata for profile {profile}"), why)
        };
        let resolved = project
            .resolve(Some(profile), project.backend, &BTreeMap::new())
            .map_err(|why| metadata_error(why.into()))?;
        cpp_standards.insert(profile, resolved.configuration.cppstd);
        if project.backend == Backend::Bazel && !project.native {
            crate::bazel::managed::validate(&resolved)?;
        }
        resolved.configuration.windows_x64()?;
        let stage = build::stage_for(root, project, profile)?;
        workspace_directory(root, &stage)?;
        let conan = Conan::new(
            root,
            &stage,
            options.offline,
            &project.settings,
            cancellation,
        )?;
        tools.extend(
            conan
                .ide_paths()
                .map(|(name, path)| (name, path.to_owned())),
        );
        let (graph, mut preparation, clang) =
            conan.prepare(project, profile, options.packages.enabled())?;
        runtime_directories.insert(
            profile,
            graph.runtime_directories().map(Path::to_owned).collect(),
        );
        if let Some(clang) = &clang {
            tools.insert("ALMOND_CLANG_CL_PATH", clang.driver.clone());
        }
        let requested_database = options
            .database
            .as_ref()
            .filter(|_| profile == database_profile);
        if project.backend == Backend::Bazel {
            let mut runner = crate::bazel::Bazel::new(
                root,
                &stage,
                &project.settings,
                resolved.configuration,
                options.offline,
                cancellation,
            )?;
            let candidate = if project.native {
                runner.set_packages(&preparation, &graph)?;
                None
            } else {
                Some(crate::bazel::managed::stage(
                    root,
                    &stage,
                    project,
                    &resolved,
                    &graph,
                    &mut runner,
                )?)
            };
            tools.extend(
                runner
                    .ide_paths()
                    .map(|(key, value)| (key, value.to_owned())),
            );
            let report = bazel::collect(
                root,
                project,
                &resolved,
                &runner,
                &project_directory,
                &mut projects,
                requested_database.is_some(),
            )
            .map_err(metadata_error)?;
            // VC++ project items are shared across configurations. Use the same
            // preferred profile as the compilation database for each Bazel output.
            for (name, headers) in report.generated_headers {
                let selected = generated_bazel_headers.entry(name).or_default();
                if profile == database_profile {
                    selected.extend(headers);
                } else {
                    for (short_path, paths) in headers {
                        selected.entry(short_path).or_insert(paths);
                    }
                }
            }
            runtime_directories
                .entry(profile)
                .or_default()
                .extend(report.runtime);
            if let Some(requested) = requested_database {
                let destination = build::database_path(root, &root.join(requested))?;
                let bytes = serde_json::to_vec_pretty(&report.compile)?;
                database = Some(storage::Database {
                    inventory: stage.join("database-inventory.json"),
                    path: destination,
                    bytes,
                });
            }
            if let Some(candidate) = candidate {
                candidate.commit(&runner, project, &resolved, &mut preparation)?;
            }
            preparations.insert(profile.to_owned(), preparation);
            continue;
        }
        {
            let xmake = Xmake::new(
                root,
                &stage,
                preparation.metadata.as_deref(),
                clang.as_ref(),
                &project.settings,
                cancellation,
                visual_studio.as_ref(),
            )?;
            xmake
                .prepare(project, &resolved, &graph, &mut preparation, Vec::new())
                .map_err(metadata_error)?;
            if project.native {
                for native in xmake.targets().map_err(metadata_error)? {
                    add_native(
                        root,
                        &project_directory,
                        project,
                        &mut projects,
                        profile,
                        native,
                    )?;
                }
            }
            if let Some(requested) = requested_database {
                database = Some(storage::Database {
                    inventory: stage.join("database-inventory.json"),
                    path: build::database_path(root, &root.join(requested))?,
                    bytes: xmake.compilation_database().map_err(metadata_error)?,
                });
            }
        }
        for projection in &mut projects {
            if project.native {
                continue;
            }
            let Some(selected) = resolved.targets.get(&projection.name) else {
                continue;
            };
            let files_started = Instant::now();
            let (files, filters) = collect_files(root, selected)?;
            projection.files.extend(files);
            projection.filters.extend(filters);
            files_ms += files_started.elapsed().as_millis();
            projection
                .dependencies
                .extend(selected.fields.edges().cloned());
            let mut settings = IntelliSense::default();
            for (id, extension) in resolved.extensions.iter().filter(|(_, row)| {
                row.backend == crate::model::ExtensionBackend::Xmake
                    && row.targets.contains(&projection.name)
            }) {
                let directory =
                    crate::xmake::extension_directory(&stage, selected.name(&projection.name), id);
                settings.includes.insert(path_text(&directory)?.to_owned());
                for file in &extension.outputs {
                    let path = directory.join(file);
                    let relative = path.strip_prefix(root)?;
                    add_filters(
                        &mut projection.filters,
                        relative.parent().unwrap_or(Path::new("")),
                    );
                    projection.files.insert(
                        relative.to_owned(),
                        crate::project_files::generated_kind(relative),
                    );
                }
            }
            let mut visit = vec![(projection.name.as_str(), true)];
            let mut seen = BTreeSet::new();
            while let Some((name, primary)) = visit.pop() {
                if !seen.insert(name) {
                    continue;
                }
                let target = &resolved.targets[name].fields;
                let inherited = target
                    .public_deps
                    .iter()
                    .chain(primary.then_some(&target.deps).into_iter().flatten());
                visit.extend(inherited.map(|dependency| (dependency.as_str(), false)));
                let includes = target.public_includes.iter().chain(
                    primary
                        .then_some(&target.private_includes)
                        .into_iter()
                        .flatten(),
                );
                for include in includes {
                    settings
                        .includes
                        .insert(path_text(&root.join(include))?.to_owned());
                }
                if primary {
                    settings
                        .includes
                        .extend(target.external_includes.iter().cloned());
                    settings
                        .defines
                        .extend(target.private_defines.iter().cloned());
                }
                settings
                    .defines
                    .extend(target.public_defines.iter().cloned());
                for row in &resolved.dependencies.host {
                    let (package, _) = row
                        .reference
                        .split_once('/')
                        .ok_or("invalid Conan reference")?;
                    for binding in row.bindings.iter().filter(|binding| {
                        binding.target == name
                            && (primary
                                || matches!(binding.visibility, crate::model::Visibility::Public))
                    }) {
                        for usage in graph.usage(package, binding)? {
                            settings
                                .includes
                                .extend(usage.includedirs.iter().flatten().cloned());
                            settings
                                .defines
                                .extend(usage.defines.iter().flatten().cloned());
                        }
                    }
                }
            }
            projection.settings.insert(profile, settings);
            if let Some(extension) = selected.kind.and_then(artifact_extension) {
                projection.artifacts.insert(
                    profile,
                    Artifact {
                        output: crate::xmake::artifacts(root, &stage, &project.settings)
                            .join("bin")
                            .join(format!("{}.{extension}", selected.name(&projection.name))),
                        rundir: root.to_owned(),
                        environment: BTreeMap::new(),
                    },
                );
            }
        }
        preparations.insert(profile.to_owned(), preparation);
    }
    for row in &mut projects {
        if let Some(headers) = generated_bazel_headers.remove(&row.name) {
            row.files.extend(
                headers
                    .into_values()
                    .flatten()
                    .map(|path| (path, ItemKind::Header)),
            );
        }
    }
    projects.retain(|row| !row.settings.is_empty());
    let selected_targets = selector.apply(&mut projects)?;
    for (name, entry) in &project.ide_projects {
        let projection = external::project(root, name, entry, &profiles)?;
        if projects.iter().any(|existing| {
            existing.name.eq_ignore_ascii_case(name)
                || existing.guid == projection.guid
                || existing.path == projection.path
        }) {
            return Err(format!("duplicate solution project {name:?}").into());
        }
        projects.push(projection);
    }
    projects.sort_by(|left, right| left.name.cmp(&right.name));
    let launch = options
        .launch
        .as_deref()
        .map(|name| {
            project
                .launches
                .get(name)
                .ok_or_else(|| format!("unknown launch {name:?}"))
        })
        .transpose()?;
    if let Some(launch) = launch
        && !projects
            .iter()
            .any(|row| row.name == launch.target && row.extension() == Some("exe"))
    {
        return Err(format!(
            "launch target {:?} is unavailable in this solution",
            launch.target
        )
        .into());
    }
    let refresh_guid = identifier(&[project.name.as_str(), "refresh", &request]);
    let refresh_project = generated
        .join("refresh")
        .join(refresh_guid.trim_matches(['{', '}']))
        .join("Refresh Solution.vcxproj");
    projects.push(Projection {
        name: "Refresh Solution".into(),
        kind: TargetKind::HeaderOnly,
        dependencies: BTreeSet::new(),
        path: refresh_project.clone(),
        guid: refresh_guid,
        files: BTreeMap::new(),
        filters: BTreeSet::new(),
        settings: profiles
            .iter()
            .map(|&profile| (profile, IntelliSense::default()))
            .collect(),
        artifacts: BTreeMap::new(),
        refresh_request: Some(request.clone()),
        group: None,
        build_override: None,
        external: None,
    });
    let metadata_ms = start.elapsed().as_millis().saturating_sub(files_ms);
    let start = Instant::now();
    let mut items: BTreeSet<_> = project
        .solution_items
        .iter()
        .map(|path| root.join(path))
        .collect();
    items.insert(root.join("almond.lua"));
    if let Some(path) = &project.dependency_file {
        items.insert(root.join(path));
    }
    let model = Export {
        root,
        name: &project.name,
        backend: project.backend,
        options: &options.overrides,
        profile_labels: profiles
            .iter()
            .map(|&name| {
                (
                    name,
                    project.profiles[name]
                        .options
                        .ide_name
                        .as_deref()
                        .unwrap_or(name),
                )
            })
            .collect(),
        profiles,
        cpp_standards,
        projects,
        items,
        directory,
        executable: std::env::current_exe()?,
        offline: options.offline,
        build_missing: options.packages.enabled(),
        tools,
        cli_tools: &options.cli_tools,
        vc_targets_path: vc_targets
            .as_ref()
            .map(|targets| targets.directory.as_path()),
        launch,
        runtime_directories,
    };
    let mut outputs = BTreeMap::new();
    for projection in &model.projects {
        if projection.external.is_some() {
            continue;
        }
        let project_file = msbuild::project(&model, projection)?;
        outputs.insert(projection.path.clone(), project_file);
        let mut filters = projection.path.as_os_str().to_os_string();
        filters.push(".filters");
        outputs.insert(
            PathBuf::from(filters),
            msbuild::filters(&model, projection)?,
        );
        for (suffix, contents) in [
            (".almond.props", msbuild::properties(&model, projection)?),
            (".almond.targets", msbuild::targets()?),
        ] {
            let mut path = projection.path.as_os_str().to_os_string();
            path.push(suffix);
            outputs.insert(PathBuf::from(path), contents);
        }
    }
    if matches!(options.ide, Editor::Rider) {
        rider::launches(&model, options.launch.as_deref(), extension, &mut outputs)?;
    }
    let mut reviewed = BTreeMap::new();
    if let Some(baseline) = baseline {
        baseline.stage(root, solution::sln(&model)?, &mut outputs, &mut reviewed)?;
    } else {
        outputs.insert(solution.clone(), solution::slnx(&model)?);
    }
    outputs.insert(
        requests.join(format!("{request}.json")),
        serde_json::to_vec_pretty(&options)?,
    );
    let mut verified_outputs = (!project.native).then(|| cache::outputs(&outputs));
    if let Some((verified, db)) = verified_outputs.as_mut().zip(database.as_ref()) {
        verified.insert(
            db.path.clone(),
            blake3::hash(&db.bytes).to_hex().to_string(),
        );
    }
    let compilation_database = database.as_ref().map(|db| db.path.clone());
    if let Some(studio) = &visual_studio {
        let current_msbuild = studio.require_msbuild()?;
        if Some(studio.fingerprint(Some(&current_msbuild))?) != toolchain {
            return Err(
                "the Visual Studio toolchain changed during IDE export. Retry the operation."
                    .into(),
            );
        }
    }
    if let Some(targets) = &vc_targets {
        targets.verify_unchanged()?;
    }
    let changed_outputs = storage::publish_export(
        root, &inventory, outputs, reviewed, database, &latest, &request,
    )?;
    let report = Report {
        solution,
        profiles: preparations,
        changed_outputs,
        request,
        refresh_project,
        project_files: model
            .projects
            .into_iter()
            .map(|row| (row.name, row.path))
            .collect(),
        selected_targets,
        compilation_database,
        msbuild,
        msbuild_mode,
        vc_targets_path: model.vc_targets_path.map(Path::to_owned),
        cache: if project.native {
            "native-metadata"
        } else {
            "prepared"
        }
        .into(),
        timing_ms: Timing {
            files: files_ms,
            metadata: metadata_ms,
            render_and_publish: start.elapsed().as_millis(),
        },
    };
    if let Some(verified) = verified_outputs {
        let mut active = crate::manifest::read(root)?;
        active.backend = project.backend;
        active.settings.cli = project.settings.cli.clone();
        active.cli_options = project.cli_options.clone();
        if let Some(key) = cache::key(
            root,
            &active,
            &options,
            &model.profiles,
            toolchain.as_deref(),
            vc_fingerprint,
        )? {
            let unchanged = match &input_key {
                Some(decided) => decided == &key,
                None => pending_key == Some(watch::fingerprint(root, &active, &options, false)?),
            };
            if unchanged {
                cache::save(&response_path, key, verified, &report)?;
            }
        }
    }
    Ok(report)
}

fn add_native<'a>(
    root: &Path,
    generated: &Path,
    project: &ProjectSpec,
    projections: &mut Vec<Projection<'a>>,
    profile: &'a str,
    native: NativeTarget,
) -> Result<()> {
    if native.name.starts_with('-') || native.name.contains(['"', '!', '%', '\r', '\n', '\t']) {
        return Err(format!(
            "native target name cannot be represented in the IDE: {:?}",
            native.name
        )
        .into());
    }
    let index = if let Some(index) = projections.iter().position(|row| row.name == native.name) {
        index
    } else {
        let guid = project
            .project_guids
            .get(&native.name)
            .cloned()
            .unwrap_or_else(|| identifier(&[&project.name, &native.name]));
        let kind = match native.kind.as_str() {
            "binary" => TargetKind::Executable,
            "static" | "object" => TargetKind::Static,
            "shared" => TargetKind::Shared,
            _ => TargetKind::HeaderOnly,
        };
        projections.push(Projection {
            name: native.name.clone(),
            kind,
            dependencies: BTreeSet::new(),
            path: generated
                .join("native")
                .join(format!("target-{guid}.vcxproj")),
            guid,
            files: BTreeMap::new(),
            filters: BTreeSet::new(),
            settings: BTreeMap::new(),
            artifacts: BTreeMap::new(),
            refresh_request: None,
            group: native
                .group
                .as_deref()
                .map(crate::manifest::group_name)
                .transpose()?,
            build_override: None,
            external: None,
        });
        projections.len() - 1
    };
    let row = &mut projections[index];
    row.dependencies.extend(native.dependencies);
    for (files, kind) in [
        (native.sources, ItemKind::Source),
        (native.headers, ItemKind::Header),
    ] {
        for file in files {
            let key = file.strip_prefix(root).unwrap_or(&file).to_owned();
            if key.is_relative() {
                add_filters(&mut row.filters, key.parent().unwrap_or(Path::new("")));
            }
            row.files.insert(key, kind);
        }
    }
    row.settings.insert(
        profile,
        IntelliSense {
            includes: native.includes.into_iter().collect(),
            defines: native.defines.into_iter().collect(),
        },
    );
    if let Some(output) = native.output {
        row.artifacts.insert(
            profile,
            Artifact {
                output,
                rundir: native.rundir.unwrap_or_else(|| root.to_owned()),
                environment: BTreeMap::new(),
            },
        );
    }
    Ok(())
}

fn read_saved(root: &Path, path: &Path) -> std::io::Result<String> {
    match fs::read_to_string(path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            let name = path.file_name().ok_or(error)?;
            fs::read_to_string(root.join("build/rider/xmake/almond/requests").join(name))
        }
        result => result,
    }
}

fn request_id(relative: &Path) -> Result<String> {
    Ok(
        blake3::hash(path_text(relative)?.replace('\\', "/").as_bytes())
            .to_hex()
            .to_string(),
    )
}

fn relative(path: &Path, from: &Path) -> Result<String> {
    let path = pathdiff::diff_paths(path, from)
        .ok_or_else(|| format!("cannot express a relative path to {}", path.display()))?;
    Ok(path_text(&path)?.replace('/', "\\"))
}

fn path_text(path: &Path) -> Result<&str> {
    path.to_str().ok_or_else(|| {
        format!(
            "Visual Studio cannot represent path {} as UTF-8",
            path.display()
        )
        .into()
    })
}

fn identifier(parts: &[&str]) -> String {
    let mut hash = blake3::Hasher::new();
    for part in parts {
        hash.update(&(part.len() as u64).to_le_bytes());
        hash.update(part.as_bytes());
    }
    let digest = hash.finalize();
    let mut id = [0; 16];
    id.copy_from_slice(&digest.as_bytes()[..16]);
    id[6] = (id[6] & 0x0f) | 0x80;
    id[8] = (id[8] & 0x3f) | 0x80;
    let mut text = String::new();
    for (index, byte) in id.iter().enumerate() {
        if [4, 6, 8, 10].contains(&index) {
            text.push('-');
        }
        text.push_str(&format!("{byte:02X}"));
    }
    text
}

impl Projection<'_> {
    fn project_profile(&self, profile: &str) -> Result<(&str, bool)> {
        if let Some(configurations) = &self.external {
            let matched = configurations.matched.get(profile);
            return Ok((
                matched.unwrap_or(&configurations.fallback),
                matched.is_some(),
            ));
        }
        if let Some((&name, _)) = self.settings.get_key_value(profile) {
            return Ok((name, true));
        }
        Ok((
            self.settings
                .keys()
                .next()
                .ok_or("target without a profile")?,
            false,
        ))
    }

    fn participates(&self) -> bool {
        self.build_override
            .unwrap_or(!matches!(self.kind, TargetKind::HeaderOnly))
    }

    fn extension(&self) -> Option<&'static str> {
        artifact_extension(self.kind)
    }
}

fn artifact_extension(kind: TargetKind) -> Option<&'static str> {
    match kind {
        TargetKind::Executable | TargetKind::Test | TargetKind::Benchmark => Some("exe"),
        TargetKind::Shared => Some("dll"),
        TargetKind::Library | TargetKind::Static => Some("lib"),
        TargetKind::HeaderOnly => None,
    }
}
