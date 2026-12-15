use crate::bazel::{self, Bazel, ConfiguredTarget};
use crate::conan::{BuildMode, Conan, PackageBuild, PreparedConan};
use crate::instrumentation::{Instrumentation, Kind};
use crate::model::{Backend, Launch, ProjectSpec, TargetKind};
use crate::process::{Cancellation, CommandOutput, CommandSpec};
use crate::storage::{publish, workspace_directory};
use crate::xmake::{NativeTarget, Xmake};
use clap::{Args, Subcommand};
use serde::Serialize;
use std::collections::BTreeMap;
use std::ffi::{OsStr, OsString};
use std::fs::{File, OpenOptions, TryLockError};
use std::path::{Path, PathBuf};
use std::thread;
use std::time::{Duration, Instant};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Args, Clone, Default)]
pub struct Options {
    /// Select a backend enabled in the workspace.
    #[arg(long)]
    pub(crate) backend: Option<Backend>,
    /// Override a declared option for the selected configuration.
    #[arg(long = "option", value_name = "NAME=VALUE")]
    overrides: Vec<String>,
    /// Select a declared build profile.
    #[arg(long)]
    pub(crate) profile: Option<String>,
    /// Select an exact target name.
    #[arg(long)]
    pub(crate) target: Option<String>,
    /// Use a named launch from almond.lua with build run.
    #[arg(long)]
    launch: Option<String>,
    /// Disable Conan remotes. Local builds still require sources and build tools.
    #[arg(long)]
    pub(crate) offline: bool,
    #[command(flatten)]
    packages: PackageBuild,
    /// Build registered editable Conan dependencies in dependency order.
    #[arg(long, conflicts_with_all = ["build_missing","no_build_missing"])]
    build_editable: bool,
    /// Export the compilation database to this file when configuring.
    #[arg(long)]
    database: Option<PathBuf>,
    /// Install into this prefix, relative to the workspace or absolute.
    #[arg(long)]
    prefix: Option<PathBuf>,
    /// Backend arguments, or application arguments for run, after --.
    #[arg(last = true, value_name = "ARG")]
    arguments: Vec<OsString>,
    #[arg(skip)]
    pub(crate) debugger: Option<crate::ide::Debugger>,
    #[arg(long, hide = true)]
    ide_diagnostics: bool,
    #[arg(skip)]
    pub(crate) force_database: bool,
    #[arg(skip)]
    pub(crate) trace: bool,
    #[arg(skip)]
    pub(crate) instrumentation: Option<Kind>,
    #[arg(skip)]
    pub(crate) instrument_packages: Vec<String>,
}

pub fn compile_database(
    root: &Path,
    project: &mut ProjectSpec,
    mut options: Options,
) -> Result<PathBuf> {
    options.force_database = true;
    execute(root, project, Command::Configure(options))?
        .compilation_database
        .ok_or_else(|| "the backend did not export a compilation database".into())
}

impl Options {
    pub(crate) fn package_mode(&self, operation: &str) -> BuildMode {
        self.packages.mode(operation, self.build_editable)
    }

    pub fn from_ide(
        saved: &crate::ide::Generate,
        profile: String,
        launch: String,
        offline: bool,
        packages: PackageBuild,
    ) -> Self {
        Self {
            backend: saved.backend,
            overrides: saved.overrides.clone(),
            profile: Some(profile),
            target: None,
            launch: Some(launch),
            offline: saved.offline || offline,
            packages: packages.override_or(saved.packages),
            build_editable: false,
            database: None,
            prefix: None,
            arguments: Vec::new(),
            debugger: None,
            ide_diagnostics: false,
            force_database: false,
            trace: false,
            instrumentation: None,
            instrument_packages: Vec::new(),
        }
    }
}

#[derive(Subcommand)]
pub enum Checks {
    /// List matching targets in the selected profile.
    List(CheckOptions),
    /// Build and run matching targets in the selected profile.
    Run(CheckOptions),
}

#[derive(Args)]
pub struct CheckOptions {
    #[command(flatten)]
    pub(crate) build: Options,
    /// Select targets by name or glob.
    #[arg(long, conflicts_with = "target")]
    filter: Option<String>,
}

pub fn checks(
    root: &Path,
    project: &mut ProjectSpec,
    command: Checks,
    kind: TargetKind,
) -> Result<serde_json::Value> {
    let (run, CheckOptions { build, filter }) = match command {
        Checks::List(options) => (false, options),
        Checks::Run(options) => (true, options),
    };
    if build.database.is_some() {
        return Err("a compilation database belongs to build configure".into());
    }
    let backend = build.backend.unwrap_or(project.backend);
    let overrides = project.parse_options(&build.overrides)?;
    let resolved = project.resolve(build.profile.as_deref(), backend, &overrides)?;
    let profile = resolved.profile.to_owned();
    let matcher = filter
        .as_deref()
        .map(globset::Glob::new)
        .transpose()?
        .map(|glob| glob.compile_matcher());
    let mut names = resolved
        .targets
        .iter()
        .filter(|(name, target)| {
            target.kind == Some(kind)
                && build.target.as_ref().is_none_or(|exact| exact == *name)
                && matcher
                    .as_ref()
                    .is_none_or(|pattern| pattern.is_match(name))
        })
        .map(|(name, _)| name.clone())
        .collect::<Vec<_>>();
    if project.native {
        if let Some(name) = &build.target {
            names.push(name.clone());
        } else if backend == Backend::Bazel && kind == TargetKind::Test {
            let configured = execute(
                root,
                project,
                Command::Configure(Options {
                    arguments: Vec::new(),
                    launch: None,
                    packages: if run {
                        build.packages
                    } else {
                        PackageBuild {
                            no_build_missing: true,
                            ..Default::default()
                        }
                    },
                    build_editable: run && build.build_editable,
                    ..build.clone()
                }),
            )?;
            names.extend(
                configured
                    .resolved_bazel_targets
                    .unwrap_or_default()
                    .into_iter()
                    .filter(|row| {
                        row.rule_class == "cc_test"
                            && matcher
                                .as_ref()
                                .is_none_or(|pattern| pattern.is_match(&row.label))
                    })
                    .map(|row| row.label),
            );
        } else {
            return Err("choose an exact native target with --target for this workspace".into());
        }
    }
    let mut results = Vec::new();
    if run {
        if names.is_empty() {
            return Err("no matching check targets in this profile".into());
        }
        if names.len() > 1 && build.launch.is_some() {
            return Err("select a single target when supplying --launch".into());
        }
        for name in &names {
            let launch = build.launch.clone().or_else(|| {
                let mut launches = project
                    .launches
                    .iter()
                    .filter(|(_, row)| row.target == *name);
                launches
                    .next()
                    .filter(|_| launches.next().is_none())
                    .map(|(name, _)| name.clone())
            });
            let result = execute(
                root,
                project,
                Command::Run(Options {
                    target: Some(name.clone()),
                    launch,
                    ..build.clone()
                }),
            )?;
            results.push(serde_json::to_value(result)?);
        }
    }
    Ok(
        serde_json::json!({"profile": profile, "backend": backend, "kind": kind, "targets": names, "results": results}),
    )
}

#[derive(Subcommand)]
pub enum Command {
    /// Prepare locked dependencies and configure native build files.
    Configure(Options),
    /// Build a project or a single target.
    Project(Options),
    /// Rebuild a project or a single target.
    Rebuild(Options),
    /// List actual targets in the selected backend configuration.
    Targets(Options),
    /// Build and install the selected target.
    Install(Options),
    /// Clean previously built targets.
    Clean(Options),
    /// Run an executable target.
    Run(Options),
}

#[derive(Serialize)]
pub struct Report<'a> {
    operation: &'static str,
    backend: Backend,
    profile: &'a str,
    target: Option<String>,
    conan: PreparedConan,
    output: CommandOutput,
    timing_ms: Timing,
    #[serde(skip_serializing_if = "Option::is_none")]
    resolved_native_targets: Option<Vec<NativeTarget>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    resolved_bazel_targets: Option<Vec<ConfiguredTarget>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) compilation_database: Option<PathBuf>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) trace_directory: Option<PathBuf>,
    #[serde(skip_serializing_if = "Option::is_none")]
    coverage_binary: Option<PathBuf>,
    #[serde(skip_serializing_if = "Option::is_none")]
    installed_prefix: Option<PathBuf>,
    #[serde(skip_serializing_if = "Option::is_none")]
    launch: Option<&'a str>,
}

#[derive(Serialize)]
struct Timing {
    conan: u128,
    configure: u128,
    operation: u128,
}

pub fn execute<'a>(
    root: &Path,
    project: &'a mut ProjectSpec,
    command: Command,
) -> Result<Report<'a>> {
    let (operation, options) = match command {
        Command::Configure(options) => ("configure", options),
        Command::Project(options) => ("build", options),
        Command::Rebuild(options) => ("rebuild", options),
        Command::Targets(options) => ("targets", options),
        Command::Install(options) => ("install", options),
        Command::Clean(options) => ("clean", options),
        Command::Run(options) => ("run", options),
    };
    let profile = options.profile.as_ref().unwrap_or(&project.default_profile);
    let target = options.target.as_deref().or_else(|| {
        options
            .launch
            .as_ref()
            .and_then(|n| project.launches.get(n))
            .map(|l| l.target.as_str())
    });
    let mut stage = format!("{operation} for profile {profile}");
    if let Some(name) = target {
        stage.push_str(&format!(", target {name}"));
    }
    execute_profile(root, project, operation, options)
        .map_err(|error| crate::output::diagnostic::context(stage, error))
}

fn execute_profile<'a>(
    root: &Path,
    project: &'a mut ProjectSpec,
    operation: &'static str,
    options: Options,
) -> Result<Report<'a>> {
    let package_mode = options.package_mode(operation);
    if let Some(backend) = options.backend {
        if !project.backends.contains(&backend) {
            return Err("the requested backend is not enabled for this workspace".into());
        }
        project.backend = backend;
    }
    project.cli_options = project.parse_options(&options.overrides)?;
    let (profile_name, profile) = project.profile(options.profile.as_deref())?;
    profile.windows_x64()?;
    if options.database.is_some() && operation != "configure" {
        return Err("--database belongs to build configure".into());
    }
    if options.launch.is_some() && operation != "run" {
        return Err("--launch belongs to build run".into());
    }
    if options.prefix.is_some() && operation != "install" {
        return Err("--prefix belongs to build install".into());
    }
    if matches!(project.backend, Backend::Bazel) {
        return execute_bazel(root, project, operation, profile_name, profile, options);
    }
    let resolved = project.resolve(Some(profile_name), project.backend, &BTreeMap::new())?;
    let launch = options
        .launch
        .as_deref()
        .map(|name| {
            project
                .launches
                .get_key_value(name)
                .ok_or_else(|| format!("unknown launch {name:?}"))
        })
        .transpose()?;
    let target = if let Some((_, launch)) = launch {
        if options
            .target
            .as_deref()
            .is_some_and(|target| target != launch.target)
        {
            return Err("the selected target differs from the launch target".into());
        }
        Some(launch.target.clone())
    } else {
        options.target
    };
    let target = if project.native {
        target
    } else {
        selected_target(&resolved.targets, target, operation == "run")?
    };
    let cancellation = Cancellation::from_console()?;
    let instrumentation = options
        .instrumentation
        .map(|kind| Instrumentation::new(root, &project.settings, profile, kind, &cancellation))
        .transpose()?;
    let _lock = workspace_lock(root, &cancellation)?;
    let stage = workspace_directory(
        root,
        &operation_stage(
            root,
            project,
            profile_name,
            options.trace,
            options.instrumentation,
        )?,
    )?;
    let conan = Conan::new(
        root,
        &stage,
        options.offline,
        &project.settings,
        &cancellation,
    )?;
    let start = Instant::now();
    let host_conf = instrumentation
        .as_ref()
        .map(|tool| tool.conan_conf(&options.instrument_packages))
        .transpose()?
        .unwrap_or_default();
    let (graph, mut conan, clang) =
        conan.prepare_for_build(project, profile_name, package_mode, &host_conf)?;
    let mut xmake = Xmake::new(
        root,
        &stage,
        conan.metadata.as_deref(),
        clang.as_ref(),
        &project.settings,
        &cancellation,
        None,
    )?;
    xmake.ide_diagnostics = options.ide_diagnostics;
    let conan_ms = start.elapsed().as_millis();
    let mut args = options.arguments;
    let mut configure = if operation == "configure" {
        std::mem::take(&mut args)
    } else {
        Vec::new()
    };
    if options.trace && matches!(profile.compiler, crate::model::Compiler::ClangCl) {
        configure.push("--cxxflags=/clang:-ftime-trace".into());
    }
    if let Some(instrumentation) = &instrumentation {
        configure.extend(instrumentation.xmake());
    }
    let start = Instant::now();
    let configuration = xmake.prepare(project, &resolved, &graph, &mut conan, configure)?;
    let (target, resolved_native_targets) = if project.native {
        let rows = xmake.targets()?;
        (
            select_native(&rows, target, operation == "run")?,
            Some(rows),
        )
    } else {
        (
            target,
            (operation == "targets")
                .then(|| xmake.targets())
                .transpose()?,
        )
    };
    let configure_ms = start.elapsed().as_millis();
    let compilation_database = if operation == "configure" {
        let destination = options
            .database
            .as_deref()
            .map(|path| root.join(path))
            .unwrap_or_else(|| stage.join("compile_commands.json"));
        Some(save_database(root, &stage, &destination, &xmake)?)
    } else {
        None
    };
    let start = Instant::now();
    let native_name = target.as_deref().map(|name| {
        resolved
            .targets
            .get(name)
            .map_or(name, |target| target.name(name))
    });
    let installed_prefix = (operation == "install")
        .then(|| install_prefix(root, Backend::Xmake, &stage, options.prefix.as_deref()));
    let output = match operation {
        "configure" | "targets" => configuration,
        "build" => xmake.build(native_name, args, false)?,
        "rebuild" => xmake.build(native_name, args, true)?,
        "clean" => xmake.clean(native_name, args)?,
        "install" => {
            xmake.build(native_name, Vec::new(), false)?;
            xmake.install(
                native_name,
                installed_prefix.as_deref().expect("installation prefix"),
                args,
            )?
        }
        "run" => {
            let target = native_name.expect("validated executable");
            if launch.is_some() || instrumentation.is_some() {
                let fallback = Launch::default();
                let launch = launch.map(|(_, launch)| launch).unwrap_or(&fallback);
                let executable = if let Some(rows) = &resolved_native_targets {
                    rows.iter()
                        .find(|row| row.name == target)
                        .and_then(|row| row.output.clone())
                        .ok_or("native executable has no resolved output")?
                } else {
                    crate::xmake::artifacts(root, &stage, &project.settings)
                        .join("bin")
                        .join(format!("{target}.exe"))
                };
                xmake.build(Some(target), Vec::new(), false)?;
                run_launch(
                    LaunchExecution {
                        root,
                        cancellation: &cancellation,
                        debugger: options.debugger.as_ref(),
                    },
                    launch,
                    executable,
                    graph.runtime_directories().chain(
                        instrumentation
                            .iter()
                            .filter_map(|config| config.runtime.as_deref()),
                    ),
                    args,
                )?
            } else {
                xmake.run_target(target, args)?
            }
        }
        _ => unreachable!("known build operation"),
    };
    let coverage_binary = if matches!(options.instrumentation, Some(Kind::Coverage)) {
        let target = native_name.ok_or("coverage build needs a target")?;
        Some(match &resolved_native_targets {
            Some(rows) => rows
                .iter()
                .find(|row| row.name == target)
                .and_then(|row| row.output.clone())
                .ok_or("coverage target has no executable output")?,
            None => crate::xmake::artifacts(root, &stage, &project.settings)
                .join("bin")
                .join(format!("{target}.exe")),
        })
    } else {
        None
    };
    Ok(Report {
        operation,
        backend: Backend::Xmake,
        profile: profile_name,
        target,
        conan,
        output,
        timing_ms: Timing {
            conan: conan_ms,
            configure: configure_ms,
            operation: start.elapsed().as_millis(),
        },
        resolved_native_targets,
        resolved_bazel_targets: None,
        compilation_database,
        trace_directory: options.trace.then(|| xmake.build_directory()),
        coverage_binary,
        installed_prefix,
        launch: launch.map(|(name, _)| name.as_str()),
    })
}

fn execute_bazel<'a>(
    root: &Path,
    project: &'a ProjectSpec,
    operation: &'static str,
    name: &'a str,
    profile: &crate::model::Profile,
    options: Options,
) -> Result<Report<'a>> {
    if project.native && !root.join("MODULE.bazel").is_file() {
        return Err("Bazel requires MODULE.bazel in the workspace".into());
    }
    let launch = options
        .launch
        .as_deref()
        .map(|name| {
            project
                .launches
                .get_key_value(name)
                .ok_or_else(|| format!("unknown launch {name:?}"))
        })
        .transpose()?;
    let requested = match launch {
        Some((_, launch))
            if options
                .target
                .as_deref()
                .is_none_or(|target| target == launch.target) =>
        {
            Some(launch.target.as_str())
        }
        Some(_) => return Err("the selected target differs from the launch target".into()),
        None => options.target.as_deref(),
    };
    let resolved = project.resolve(Some(name), Backend::Bazel, &BTreeMap::new())?;
    if !project.native {
        bazel::managed::validate(&resolved)?;
    }
    let managed_target = if !project.native {
        let selected = if operation == "run" && requested.is_none() {
            selected_target(&resolved.targets, None, true)?
        } else {
            requested
                .or_else(|| {
                    (!matches!(operation, "clean" | "targets"))
                        .then(|| {
                            project
                                .package
                                .as_ref()
                                .map(|package| package.main_target.as_str())
                        })
                        .flatten()
                })
                .map(str::to_owned)
        };
        selected
            .as_deref()
            .map(|target| bazel::managed::target(&resolved, target))
            .transpose()?
    } else {
        None
    };
    let chosen = managed_target.as_deref().or(requested);
    if let Some(target) = chosen
        && (!target.starts_with("//")
            || !target.contains(':')
            || target.contains([' ', '\n', '\r', '\0', '(', ')', '"']))
    {
        return Err("choose an exact native Bazel label with --target //package:name".into());
    }
    let cancellation = Cancellation::from_console()?;
    let instrumentation = options
        .instrumentation
        .map(|kind| Instrumentation::new(root, &project.settings, profile, kind, &cancellation))
        .transpose()?;
    let _lock = workspace_lock(root, &cancellation)?;
    let stage = workspace_directory(
        root,
        &operation_stage(root, project, name, options.trace, options.instrumentation)?,
    )?;
    let start = Instant::now();
    let conan = Conan::new(
        root,
        &stage,
        options.offline,
        &project.settings,
        &cancellation,
    )?;
    let host_conf = instrumentation
        .as_ref()
        .map(|tool| tool.conan_conf(&options.instrument_packages))
        .transpose()?
        .unwrap_or_default();
    let (graph, mut conan, _) =
        conan.prepare_for_build(project, name, options.package_mode(operation), &host_conf)?;
    let conan_ms = start.elapsed().as_millis();
    let start = Instant::now();
    let mut bazel = Bazel::new(
        root,
        &stage,
        &project.settings,
        profile,
        options.offline,
        &cancellation,
    )?;
    bazel.ide_diagnostics = options.ide_diagnostics;
    if let Some(instrumentation) = &instrumentation {
        bazel.add_configuration(instrumentation.bazel());
    }
    let candidate = if project.native {
        bazel.set_packages(&conan, &graph)?;
        None
    } else {
        Some(bazel::managed::stage(
            root, &stage, project, &resolved, &graph, &mut bazel,
        )?)
    };
    let configure = start.elapsed().as_millis();
    let start = Instant::now();
    let database = options
        .database
        .as_ref()
        .map(|path| root.join(path))
        .or_else(|| {
            options
                .force_database
                .then(|| stage.join("compile_commands.json"))
        });
    let database_flags = database.as_ref().map(|_| options.arguments.clone());
    let mut arguments = options.arguments;
    if options.trace && matches!(profile.compiler, crate::model::Compiler::ClangCl) {
        arguments.push("--cxxopt=/clang:-ftime-trace".into());
    }
    let installed_prefix = (operation == "install")
        .then(|| install_prefix(root, Backend::Bazel, &stage, options.prefix.as_deref()));
    let output = if operation == "run" {
        let target = chosen.ok_or("Bazel run needs --target //package:name")?;
        bazel.execute("build", chosen, Vec::new())?;
        let metadata = bazel
            .outputs(target)?
            .into_iter()
            .find(|row| row.label == target)
            .ok_or_else(|| format!("Bazel did not resolve executable {target:?}"))?;
        let executable = metadata
            .executable
            .ok_or("the selected Bazel target is not executable")?;
        let mut config = launch.map(|(_, launch)| launch.clone()).unwrap_or_default();
        config.environment.insert(
            "RUNFILES_DIR".into(),
            format!("{}.runfiles", executable.display()),
        );
        config.environment.insert(
            "RUNFILES_MANIFEST_FILE".into(),
            format!("{}.runfiles_manifest", executable.display()),
        );
        let runtime = graph
            .runtime_directories()
            .chain(
                instrumentation
                    .iter()
                    .filter_map(|config| config.runtime.as_deref()),
            )
            .chain(
                metadata
                    .runfiles
                    .iter()
                    .filter(|file| {
                        file.extension()
                            .is_some_and(|ext| ext.eq_ignore_ascii_case("dll"))
                    })
                    .filter_map(|file| file.parent()),
            );
        run_launch(
            LaunchExecution {
                root,
                cancellation: &cancellation,
                debugger: options.debugger.as_ref(),
            },
            &config,
            executable,
            runtime,
            arguments,
        )?
    } else if let Some(prefix) = &installed_prefix {
        let default = format!("//:{}", project.name);
        let target = chosen.unwrap_or(&default);
        let output = bazel.execute("build", Some(target), arguments)?;
        install_bazel(&bazel, target, prefix)?;
        output
    } else {
        bazel.execute(operation, chosen, arguments)?
    };
    if let Some(candidate) = candidate {
        candidate.commit(&bazel, project, &resolved, &mut conan)?;
    }
    let resolved_bazel_targets = matches!(operation, "configure" | "targets")
        .then(|| bazel::read_targets(&output.stdout))
        .transpose()?;
    let compilation_database = match database {
        Some(requested) => {
            let destination = database_path(root, &requested)?;
            let bytes = bazel.compilation_database(chosen, database_flags.unwrap_or_default())?;
            publish(
                root,
                &stage.join("database-inventory.json"),
                BTreeMap::from([(destination.clone(), bytes)]),
            )?;
            Some(destination)
        }
        None => None,
    };
    let coverage_binary = if matches!(options.instrumentation, Some(Kind::Coverage)) {
        let target = chosen.ok_or("coverage build needs a target")?;
        Some(
            bazel
                .outputs(target)?
                .into_iter()
                .find(|row| row.label == target)
                .and_then(|row| row.executable)
                .ok_or("coverage target has no executable output")?,
        )
    } else {
        None
    };
    Ok(Report {
        operation,
        backend: Backend::Bazel,
        profile: name,
        target: options.target,
        conan,
        output,
        timing_ms: Timing {
            conan: conan_ms,
            configure,
            operation: start.elapsed().as_millis(),
        },
        resolved_native_targets: None,
        resolved_bazel_targets,
        compilation_database,
        trace_directory: if options.trace
            && matches!(profile.compiler, crate::model::Compiler::ClangCl)
        {
            Some(bazel.execution_root()?.join("bazel-out"))
        } else {
            None
        },
        coverage_binary,
        installed_prefix,
        launch: launch.map(|(name, _)| name.as_str()),
    })
}

struct LaunchExecution<'a> {
    root: &'a Path,
    cancellation: &'a Cancellation,
    debugger: Option<&'a crate::ide::Debugger>,
}

fn run_launch<'a>(
    execution: LaunchExecution<'_>,
    launch: &Launch,
    executable: PathBuf,
    runtime: impl Iterator<Item = &'a Path>,
    extra: Vec<OsString>,
) -> Result<CommandOutput> {
    let LaunchExecution {
        root,
        cancellation,
        debugger,
    } = execution;
    let directory = dunce::canonicalize(root.join(launch.directory.as_deref().unwrap_or(".")))?;
    if !directory.is_dir() || !directory.starts_with(root) {
        return Err("launch working directory must be inside the workspace".into());
    }
    let mut args: Vec<OsString> = launch.arguments.iter().map(Into::into).collect();
    args.extend(extra);
    let mut environment: BTreeMap<OsString, Option<OsString>> = launch
        .environment
        .iter()
        .filter(|(name, _)| !name.eq_ignore_ascii_case("PATH"))
        .map(|(name, value)| (name.into(), Some(value.into())))
        .collect();
    let path = launch
        .environment
        .iter()
        .find(|(name, _)| name.eq_ignore_ascii_case("PATH"))
        .map(|(_, value)| OsString::from(value))
        .or_else(|| std::env::var_os("PATH"))
        .unwrap_or_default();
    let executable_directory = executable
        .parent()
        .ok_or("launch executable has no parent directory")?;
    let mut seen = std::collections::BTreeSet::new();
    let paths = std::iter::once(executable_directory.to_owned())
        .chain(runtime.map(Path::to_owned))
        .chain(std::env::split_paths(&path))
        .filter(|path| seen.insert(path.clone()));
    environment.insert(
        OsStr::new("PATH").to_owned(),
        Some(std::env::join_paths(paths)?),
    );
    let command = CommandSpec {
        executable,
        args,
        directory,
        environment,
        timeout: if debugger.is_some() {
            Duration::MAX
        } else {
            Duration::from_secs(900)
        },
    };
    let logs = root.join("build/almond/logs");
    let output = match debugger {
        Some(debugger) => command.debug(&logs, cancellation, debugger),
        None => command.run(&logs, "launch-", cancellation),
    }?;
    Ok(output.require_success(&command.executable)?)
}

pub fn save_database(
    root: &Path,
    stage: &Path,
    requested: &Path,
    xmake: &Xmake<'_>,
) -> Result<PathBuf> {
    let destination = database_path(root, requested)?;
    let bytes = xmake.compilation_database()?;
    publish(
        root,
        &stage.join("database-inventory.json"),
        BTreeMap::from([(destination.clone(), bytes)]),
    )?;
    Ok(destination)
}

pub(crate) fn database_path(root: &Path, requested: &Path) -> Result<PathBuf> {
    let output_name = requested
        .file_name()
        .ok_or("compilation database path needs a filename")?;
    let parent = workspace_directory(
        root,
        requested
            .parent()
            .ok_or("compilation database path has no parent")?,
    )?;
    Ok(parent.join(output_name))
}

fn select_native(
    rows: &[NativeTarget],
    name: Option<String>,
    runnable: bool,
) -> Result<Option<String>> {
    if let Some(name) = name {
        let row = rows
            .iter()
            .find(|row| row.name == name)
            .ok_or_else(|| format!("unknown native Xmake target {name:?}"))?;
        if name.starts_with('-') || (runnable && row.kind != "binary") {
            return Err(format!(
                "native Xmake target {name:?} cannot be selected for this operation"
            )
            .into());
        }
        return Ok(Some(name));
    }
    if !runnable {
        return Ok(None);
    }
    let mut candidates = rows
        .iter()
        .filter(|row| row.kind == "binary" && !row.name.starts_with('-'));
    let target = candidates
        .next()
        .ok_or("the native workspace has no runnable targets")?;
    if candidates.next().is_some() {
        return Err("choose a native executable target with --target".into());
    }
    Ok(Some(target.name.clone()))
}

pub fn stage(root: &Path, profile: &str) -> PathBuf {
    root.join("build/almond/xmake")
        .join(format!("profile-{profile}"))
}

pub fn stage_for(root: &Path, project: &ProjectSpec, profile: &str) -> Result<PathBuf> {
    let directory = match project.backend {
        Backend::Xmake => stage(root, profile),
        Backend::Bazel => root.join("build/almond/bazel").join(profile),
    };
    if project.cli_options.is_empty() {
        return Ok(directory);
    }
    let key = blake3::hash(&serde_json::to_vec(&project.cli_options)?).to_hex();
    let name = directory
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or("invalid build profile name")?;
    Ok(directory.with_file_name(format!("{name}-options-{}", &key.as_str()[..12])))
}

fn operation_stage(
    root: &Path,
    project: &ProjectSpec,
    profile: &str,
    trace: bool,
    instrumentation: Option<Kind>,
) -> Result<PathBuf> {
    let stage = stage_for(root, project, profile)?;
    let suffix = if trace {
        "compile-trace"
    } else if let Some(instrumentation) = instrumentation {
        instrumentation.name()
    } else {
        return Ok(stage);
    };
    let mut name = stage
        .file_name()
        .ok_or("missing build profile directory")?
        .to_os_string();
    name.push("-");
    name.push(suffix);
    Ok(stage.with_file_name(name))
}

fn install_prefix(root: &Path, backend: Backend, stage: &Path, prefix: Option<&Path>) -> PathBuf {
    prefix.map_or_else(
        || {
            let builder = match backend {
                Backend::Xmake => "xmake",
                Backend::Bazel => "bazel",
            };
            root.join("build/install")
                .join(builder)
                .join(stage.file_name().expect("profile stage"))
        },
        |path| root.join(path),
    )
}

fn install_bazel(bazel: &Bazel<'_>, target: &str, prefix: &Path) -> Result<()> {
    let mut files = BTreeMap::new();
    for path in bazel
        .outputs(target)?
        .into_iter()
        .filter(|row| row.label == target)
        .flat_map(|row| row.files)
    {
        if !path.is_file() {
            continue;
        }
        let binary = path.extension().is_some_and(|suffix| {
            ["exe", "dll", "pdb"]
                .iter()
                .any(|name| suffix.eq_ignore_ascii_case(name))
        });
        let destination = prefix
            .join(if binary { "bin" } else { "lib" })
            .join(path.file_name().ok_or("missing Bazel artifact name")?);
        if files.insert(destination.clone(), path).is_some() {
            return Err(format!(
                "multiple Bazel outputs would occupy {}",
                destination.display()
            )
            .into());
        }
    }
    if files.is_empty() {
        return Err(format!("Bazel target {target} did not expose a file to install").into());
    }
    for (destination, source) in files {
        let parent = destination.parent().expect("installation directory");
        std::fs::create_dir_all(parent)?;
        let mut candidate = tempfile::NamedTempFile::new_in(parent)?;
        std::io::copy(&mut std::fs::File::open(source)?, &mut candidate)?;
        candidate.persist(destination)?;
    }
    Ok(())
}

pub fn workspace_lock(root: &Path, cancellation: &Cancellation) -> Result<File> {
    let work = workspace_directory(root, Path::new("build/almond"))?;
    let file = OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(work.join("workspace.lock"))?;
    let started = Instant::now();
    loop {
        match file.try_lock() {
            Ok(()) => return Ok(file),
            Err(TryLockError::Error(error)) => return Err(error.into()),
            Err(TryLockError::WouldBlock) => {}
        }
        if cancellation.requested() {
            return Err("cancelled while waiting for workspace preparation".into());
        }
        if started.elapsed() >= Duration::from_secs(900) {
            return Err("timed out waiting for workspace preparation".into());
        }
        thread::sleep(Duration::from_millis(50));
    }
}

fn selected_target(
    targets: &BTreeMap<String, crate::model::Target>,
    name: Option<String>,
    runnable: bool,
) -> Result<Option<String>> {
    let executable = |kind: Option<TargetKind>| kind.is_some_and(TargetKind::executable);
    if let Some(name) = name {
        let target = targets
            .get(&name)
            .ok_or_else(|| format!("unknown target {name:?}"))?;
        if runnable && !executable(target.kind) {
            return Err(format!("target {name:?} is not executable").into());
        }
        return Ok(Some(name));
    }
    if !runnable {
        return Ok(None);
    }
    let mut candidates = targets.iter().filter(|(_, target)| executable(target.kind));
    let (first, _) = candidates
        .next()
        .ok_or("the workspace has no runnable targets")?;
    if candidates.next().is_some() {
        return Err("choose an executable target with --target".into());
    }
    Ok(Some(first.clone()))
}
