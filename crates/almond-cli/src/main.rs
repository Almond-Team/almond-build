mod bazel;
mod bench;
mod build;
mod compile_trace;
mod conan;
mod coverage;
mod deps;
mod environment;
mod ide;
mod inspect;
mod instrumentation;
mod lua_text;
mod luals;
mod managed;
mod manifest;
mod migration;
mod model;
mod output;
mod process;
mod profile_trace;
mod project_edit;
mod project_files;
mod qualification;
mod quality;
mod release;
mod scaffold;
mod settings;
mod shaders;
mod storage;
mod toolchain;
mod xmake;

use clap::{CommandFactory, FromArgMatches, Parser, Subcommand};
use serde::Serialize;
use std::collections::BTreeMap;
use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

#[derive(Parser)]
#[command(
    name = "almond",
    bin_name = "almond",
    version,
    about = "Build and inspect Almond workspaces"
)]
struct Cli {
    /// Begin workspace discovery in this directory.
    #[arg(long, global = true)]
    workspace: Option<PathBuf>,
    /// Change the result format. Defaults to human in a terminal and unwrapped JSON otherwise.
    #[arg(long, global = true)]
    format: Option<output::Format>,
    /// Control ANSI styling in human output.
    #[arg(long, global = true, default_value = "auto")]
    color: output::Color,
    /// Disable interaction with child tools.
    #[arg(long, global = true)]
    non_interactive: bool,
    #[command(flatten)]
    tools: settings::ToolPaths,
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Inspect resolved dependencies or review changes to them.
    Deps {
        #[command(subcommand)]
        action: deps::Command,
    },
    /// Discover pinned build tools and validate the Windows SDK.
    Env {
        #[command(subcommand)]
        action: environment::Command,
    },
    /// Configure, build, run, or clean a workspace.
    Build {
        #[command(flatten)]
        options: build::Options,
        #[command(subcommand)]
        action: Option<Box<build::Command>>,
    },
    /// Compile targets or export the configured compiler commands.
    Compile {
        #[command(subcommand)]
        action: Compile,
    },
    /// Generate IDE projects from the workspace model.
    Ide {
        #[command(subcommand)]
        action: ide::Command,
    },
    /// Inspect executable metadata, symbols or compiler IR.
    Inspect {
        #[command(subcommand)]
        action: inspect::Command,
    },
    /// Create and test packages using the selected Conan graph.
    Package {
        #[command(subcommand)]
        action: conan::package::Command,
    },
    /// Run source formatters, linters and documentation tools.
    Quality {
        #[command(subcommand)]
        action: quality::Command,
    },
    /// Run or inspect test harnesses in an Almond Build checkout.
    Qualify {
        #[command(subcommand)]
        action: qualification::Command,
    },
    /// Inspect project declarations.
    Project {
        #[command(subcommand)]
        action: Project,
    },
    /// List and run tests for a build profile.
    Test {
        #[command(subcommand)]
        action: Test,
    },
    /// Run declared performance workloads.
    Perf {
        #[command(subcommand)]
        action: Performance,
    },
    /// Inspect release provenance and required qualification evidence.
    Release {
        #[command(subcommand)]
        action: release::Command,
    },
    #[cfg(windows)]
    #[command(hide = true)]
    VisualStudioAdapter {
        #[command(subcommand)]
        action: ide::visual_studio::Command,
    },
    #[cfg(windows)]
    #[command(hide = true)]
    CompilerDriver(bazel::msvc::Options),
    /// Run workspace tools.
    #[command(visible_alias = "tools")]
    Tool {
        #[command(subcommand)]
        action: Tool,
    },
}

#[derive(Subcommand)]
enum Performance {
    /// List or run benchmark targets.
    Bench {
        #[command(subcommand)]
        action: bench::Command,
    },
    /// Record and analyze sampled Windows CPU profiles.
    Profile {
        #[command(subcommand)]
        action: profile_trace::Command,
    },
    /// Build a project's declared LTO or PGO workflow.
    Optimize {
        mode: Optimize,
        #[command(flatten)]
        options: build::Options,
    },
}

#[derive(Clone, Copy, clap::ValueEnum)]
enum Optimize {
    Lto,
    Pgo,
    Spgo,
}

#[derive(Subcommand)]
enum Test {
    /// List matching tests in a profile.
    List(build::CheckOptions),
    /// Build and run matching tests.
    Run(build::CheckOptions),
    /// Build and run a declared fuzzing executable.
    Fuzz(build::Options),
    /// Build and run tests in an isolated sanitizer configuration.
    Sanitize {
        #[arg(long)]
        kind: instrumentation::Sanitizer,
        #[command(flatten)]
        options: build::CheckOptions,
    },
    /// Collect raw LLVM coverage or merge it into a report.
    Coverage {
        #[command(subcommand)]
        action: coverage::Command,
    },
}

#[derive(Subcommand)]
enum Compile {
    /// Prepare and compile a project or a target.
    Project(build::Options),
    /// Export the compilation database from the active backend.
    Database(build::Options),
    /// Record compiler timing in an isolated build configuration.
    Trace(build::Options),
    /// Build a backend shader target or compile and validate workspace SPIR-V.
    Shaders(shaders::Options),
    /// Inspect local sccache and ccache statistics.
    Cache {
        /// Operation to perform.
        operation: CacheOperation,
    },
}

#[derive(Clone, Copy, clap::ValueEnum)]
enum CacheOperation {
    Status,
}

#[derive(Subcommand)]
enum Tool {
    /// List tool versions pinned for Windows.
    List,
    /// Install LuaLS settings and Almond DSL declarations in the workspace.
    Luals,
    /// Run an executable with the workspace as its working directory.
    Run {
        /// Activate the toolchain for this profile before running the executable.
        #[arg(long)]
        profile: Option<String>,
        /// Time allowed for the process tree, in seconds.
        #[arg(long, default_value_t = 900, value_parser = clap::value_parser!(u64).range(1..))]
        timeout: u64,
        /// Executable name or path.
        executable: OsString,
        /// Arguments passed directly to the executable, after --.
        #[arg(last = true, value_name = "ARG")]
        args: Vec<OsString>,
    },
}

#[derive(Subcommand)]
enum Project {
    /// Create a Lua workspace.
    Init(scaffold::Init),
    /// Register existing native Conan and Xmake definitions.
    Adopt(scaffold::Settings),
    /// Preview, apply, or roll back migration from almond.toml to almond.lua.
    Migrate {
        #[command(subcommand)]
        action: migration::Command,
    },
    /// Parse Lua 5.4 source and optionally check formatting with StyLua.
    CheckLua(manifest::style::Options),
    /// Resolve target conditions for a declared profile and backend.
    Resolve {
        #[arg(long)]
        profile: Option<String>,
        #[arg(long)]
        backend: Option<model::Backend>,
        /// Override a declared option with NAME=VALUE.
        #[arg(long = "option", value_name = "NAME=VALUE")]
        options: Vec<String>,
    },
    /// Print project metadata.
    Info,
    /// Prepare managed inputs for build profiles or check their current receipts.
    Generate(managed::Options),
    /// Add generated-output rules to the workspace's ignore files.
    AddIgnore {
        /// List missing rules without changing files.
        #[arg(long)]
        check: bool,
    },
    /// Inspect or enable optional project integrations.
    Feature {
        #[command(subcommand)]
        action: project_edit::Feature,
    },
    /// Explain settings for the requested profile and where their values came from.
    ExplainConfig {
        #[arg(long)]
        profile: Option<String>,
        /// Explain this backend instead of the workspace default.
        #[arg(long)]
        backend: Option<model::Backend>,
    },
    /// Inspect named profiles.
    Profile {
        #[command(subcommand)]
        action: Profile,
    },
}

#[derive(Subcommand)]
enum Profile {
    /// List declared profiles and the default selection.
    List,
    /// Print the effective settings of a profile.
    Show {
        /// Profile identifier. Defaults to the workspace default.
        name: Option<String>,
    },
    /// Add a profile to TOML or print the equivalent Lua declaration.
    Add(project_edit::AddProfile),
    /// Change the default in TOML or print the Lua workspace declaration.
    Default { name: String },
}

#[derive(Serialize)]
struct ProjectInfo<'a> {
    root: &'a Path,
    #[serde(flatten)]
    project: &'a model::ProjectSpec,
    lockfiles: Lockfiles,
}

#[derive(Serialize)]
struct Lockfiles {
    conan: PathBuf,
    #[serde(skip_serializing_if = "Option::is_none")]
    bzlmod: Option<PathBuf>,
}

impl Command {
    fn operation(&self) -> &'static str {
        match self {
            Self::Deps {
                action: deps::Command::Graph(_),
            } => "deps.graph",
            Self::Deps {
                action: deps::Command::List(_),
            } => "deps.list",
            Self::Deps {
                action: deps::Command::Check(_),
            } => "deps.check",
            Self::Deps {
                action: deps::Command::Catalog(_),
            } => "deps.catalog",
            Self::Deps {
                action: deps::Command::Remote { .. },
            } => "deps.remote",
            Self::Deps {
                action: deps::Command::Options { .. },
            } => "deps.options",
            Self::Deps {
                action: deps::Command::Sync(_),
            } => "deps.sync",
            Self::Deps {
                action: deps::Command::Why { .. },
            } => "deps.why",
            Self::Deps {
                action: deps::Command::Lock { .. },
            } => "deps.lock",
            Self::Deps {
                action: deps::Command::Bzlmod { .. },
            } => "deps.bzlmod",
            Self::Deps {
                action: deps::Command::Add(_),
            } => "deps.add",
            Self::Deps {
                action: deps::Command::Remove(_),
            } => "deps.remove",
            Self::Deps {
                action: deps::Command::Update(_),
            } => "deps.update",
            Self::Deps {
                action: deps::Command::Vendor { .. },
            } => "deps.vendor",
            Self::Deps {
                action: deps::Command::Editable { .. },
            } => "deps.editable",
            Self::Build { .. } => "build",
            Self::Compile {
                action: Compile::Project(_),
            } => "compile.project",
            Self::Compile {
                action: Compile::Database(_),
            } => "compile.database",
            Self::Compile {
                action: Compile::Trace(_),
            } => "compile.trace",
            Self::Compile {
                action: Compile::Shaders(_),
            } => "compile.shaders",
            Self::Compile {
                action: Compile::Cache { .. },
            } => "compile.cache.status",
            Self::Env { .. } => "env",
            Self::Package { action } => action.operation(),
            Self::Quality { action } => action.operation(),
            Self::Qualify { action } => action.operation(),
            Self::Test {
                action: Test::Coverage { action },
            } => action.operation(),
            Self::Test {
                action: Test::Fuzz(_),
            } => "test.fuzz",
            Self::Test {
                action: Test::Sanitize { .. },
            } => "test.sanitize",
            Self::Test { .. } => "test",
            Self::Perf {
                action: Performance::Optimize { .. },
            } => "perf.optimize",
            Self::Perf {
                action: Performance::Bench { action },
            } => action.operation(),
            Self::Perf {
                action: Performance::Profile { action },
            } => action.operation(),
            Self::Release { .. } => "release",
            #[cfg(windows)]
            Self::VisualStudioAdapter { .. } => "visual-studio-adapter",
            #[cfg(windows)]
            Self::CompilerDriver(_) => "compiler-driver",
            Self::Ide {
                action: ide::Command::Generate(_),
            } => "ide.generate",
            Self::Ide {
                action: ide::Command::Open { .. },
            } => "ide.open",
            Self::Ide {
                action: ide::Command::Run(_),
            } => "ide.run",
            Self::Ide {
                action: ide::Command::Debug { .. },
            } => "ide.debug",
            Self::Ide {
                action: ide::Command::Refresh { .. },
            } => "ide.refresh",
            Self::Ide {
                action: ide::Command::Watch { .. },
            } => "ide.watch",
            Self::Inspect { action } => action.operation(),
            Self::Tool { action: Tool::List } => "tool.list",
            Self::Tool {
                action: Tool::Luals,
            } => "tool.luals",
            Self::Tool { .. } => "tool.run",
            Self::Project {
                action: Project::Init(_),
            } => "project.init",
            Self::Project {
                action: Project::Adopt(_),
            } => "project.adopt",
            Self::Project {
                action: Project::Migrate { .. },
            } => "project.migrate",
            Self::Project {
                action: Project::CheckLua(_),
            } => "project.check-lua",
            Self::Project {
                action: Project::Resolve { .. },
            } => "project.resolve",
            Self::Project {
                action: Project::Info,
            } => "project.info",
            Self::Project {
                action: Project::Generate(_),
            } => "project.generate",
            Self::Project {
                action: Project::AddIgnore { .. },
            } => "project.add-ignore",
            Self::Project {
                action: Project::Feature { .. },
            } => "project.feature",
            Self::Project {
                action: Project::ExplainConfig { .. },
            } => "project.explain-config",
            Self::Project {
                action:
                    Project::Profile {
                        action: Profile::List,
                    },
            } => "project.profile.list",
            Self::Project {
                action:
                    Project::Profile {
                        action: Profile::Show { .. },
                    },
            } => "project.profile.show",
            Self::Project {
                action:
                    Project::Profile {
                        action: Profile::Add(_),
                    },
            } => "project.profile.add",
            Self::Project {
                action:
                    Project::Profile {
                        action: Profile::Default { .. },
                    },
            } => "project.profile.default",
        }
    }
}

fn run(cli: Cli, sink: &output::Output) -> Result<(), Box<dyn std::error::Error>> {
    let start = match cli.workspace {
        Some(path) => path,
        None => std::env::current_dir()?,
    };
    let command = match cli.command {
        Command::Project {
            action: Project::Init(options),
        } => return Ok(sink.success(scaffold::init(&start, options, cli.tools)?)?),
        Command::Project {
            action: Project::Adopt(options),
        } => return Ok(sink.success(scaffold::adopt(&start, options, cli.tools)?)?),
        Command::Project {
            action: Project::Migrate { action },
        } => return Ok(sink.success(migration::execute(&start, action)?)?),
        Command::Project {
            action: Project::CheckLua(options),
        } => return Ok(sink.success(manifest::style::check(&start, options)?)?),
        Command::Release { action } => return Ok(sink.success(release::execute(action)?)?),
        Command::Deps {
            action: deps::Command::Catalog(options),
        } => return Ok(sink.success(deps::catalog::execute(options)?)?),
        Command::Qualify { action } => {
            return Ok(sink.success(qualification::execute(&start, action)?)?);
        }
        Command::Perf {
            action: Performance::Bench { action },
        } if !matches!(&action, bench::Command::List(_) | bench::Command::Run(_)) => {
            let root = manifest::discover(&start).unwrap_or(dunce::canonicalize(&start)?);
            return Ok(sink.success(bench::without_project(&root, action)?)?);
        }
        Command::Tool { action: Tool::List } => {
            return Ok(sink.success(environment::pinned_versions()?)?);
        }
        Command::Tool {
            action: Tool::Luals,
        } => {
            let root = manifest::discover(&start)?;
            return Ok(sink.success(luals::install(&root)?)?);
        }
        #[cfg(windows)]
        Command::VisualStudioAdapter { action } => {
            return Ok(sink.success(ide::visual_studio::execute(action)?)?);
        }
        Command::Env { action } => {
            return Ok(sink.success(environment::execute(&start, cli.tools, action)?)?);
        }
        command => command,
    };
    let root = manifest::discover(&start)?;
    let mut project = manifest::read(&root)?;
    project.settings.cli = cli.tools;
    match command {
        Command::Project {
            action:
                Project::Init(_) | Project::Adopt(_) | Project::Migrate { .. } | Project::CheckLua(_),
        } => unreachable!("handled before workspace discovery"),
        Command::Release { .. } => unreachable!("handled before workspace discovery"),
        Command::Qualify { .. } => unreachable!("handled before workspace discovery"),
        Command::Tool {
            action: Tool::List | Tool::Luals,
        } => unreachable!("handled before workspace evaluation"),
        #[cfg(windows)]
        Command::VisualStudioAdapter { .. } => unreachable!("handled before workspace discovery"),
        #[cfg(windows)]
        Command::CompilerDriver(_) => unreachable!("uses the compiler output protocol"),
        Command::Env { .. } => unreachable!("handled before workspace discovery"),
        Command::Deps { action } => Ok(sink.success(deps::execute(&root, project, action)?)?),
        Command::Ide {
            action: ide::Command::Watch { request },
        } => Ok(sink.success(ide::watch::run(&root, project, request, sink)?)?),
        Command::Ide {
            action: ide::Command::Run(options),
        } => Ok(sink.success(ide::run(&root, &mut project, options, None)?)?),
        Command::Ide {
            action:
                ide::Command::Debug {
                    editor,
                    options,
                    executable,
                },
        } => Ok(sink.success(ide::run(
            &root,
            &mut project,
            options,
            Some((editor, executable)),
        )?)?),
        Command::Ide { action } => Ok(sink.success(ide::execute(&root, &mut project, action)?)?),
        Command::Inspect { action } => {
            Ok(sink.success(inspect::execute(&root, &mut project, action)?)?)
        }
        Command::Package { action } => {
            Ok(sink.success(conan::package::execute(&root, &mut project, action)?)?)
        }
        Command::Quality { action } => {
            Ok(sink.success(quality::execute(&root, &mut project, action)?)?)
        }
        Command::Build { options, action } => Ok(sink.success(build::execute(
            &root,
            &mut project,
            action.map_or(build::Command::Project(options), |action| *action),
        )?)?),
        Command::Compile {
            action: Compile::Project(options),
        } => Ok(sink.success(build::execute(
            &root,
            &mut project,
            build::Command::Project(options),
        )?)?),
        Command::Compile {
            action: Compile::Database(options),
        } => {
            let database = build::compile_database(&root, &mut project, options)?;
            Ok(sink.success(serde_json::json!({"database": database}))?)
        }
        Command::Compile {
            action: Compile::Trace(options),
        } => Ok(sink.success(compile_trace::execute(&root, &mut project, options)?)?),
        Command::Compile {
            action: Compile::Shaders(options),
        } => Ok(sink.success(shaders::execute(&root, &mut project, options)?)?),
        Command::Compile {
            action:
                Compile::Cache {
                    operation: CacheOperation::Status,
                },
        } => Ok(sink.success(environment::compiler_cache(&root)?)?),
        Command::Test {
            action: Test::List(options),
        } => Ok(sink.success(build::checks(
            &root,
            &mut project,
            build::Checks::List(options),
            model::TargetKind::Test,
        )?)?),
        Command::Test {
            action: Test::Run(options),
        } => Ok(sink.success(build::checks(
            &root,
            &mut project,
            build::Checks::Run(options),
            model::TargetKind::Test,
        )?)?),
        Command::Test {
            action: Test::Fuzz(options),
        } => {
            if options.target.is_none() {
                return Err("test fuzz requires --target".into());
            }
            Ok(sink.success(build::execute(
                &root,
                &mut project,
                build::Command::Run(options),
            )?)?)
        }
        Command::Test {
            action: Test::Sanitize { kind, mut options },
        } => {
            options.build.sanitizer = Some(kind);
            Ok(sink.success(build::checks(
                &root,
                &mut project,
                build::Checks::Run(options),
                model::TargetKind::Test,
            )?)?)
        }
        Command::Test {
            action: Test::Coverage { action },
        } => Ok(sink.success(coverage::execute(&root, &project, action)?)?),
        Command::Perf {
            action: Performance::Optimize { mode, mut options },
        } => {
            let target = match mode {
                Optimize::Lto => "optimize-lto",
                Optimize::Pgo => "optimize-pgo",
                Optimize::Spgo => "optimize-spgo",
            };
            options.target.get_or_insert_with(|| {
                if options.backend.unwrap_or(project.backend) == model::Backend::Bazel
                    && project.native
                {
                    format!("//:{target}")
                } else {
                    target.into()
                }
            });
            Ok(sink.success(build::execute(
                &root,
                &mut project,
                build::Command::Project(options),
            )?)?)
        }
        Command::Perf {
            action: Performance::Bench { action },
        } => Ok(sink.success(bench::execute(&root, &mut project, action)?)?),
        Command::Perf {
            action: Performance::Profile { action },
        } => Ok(sink.success(profile_trace::execute(&root, &project.settings, action)?)?),
        Command::Project {
            action: Project::Info,
        } => Ok(sink.success(ProjectInfo {
            root: &root,
            project: &project,
            lockfiles: Lockfiles {
                conan: root.join("conan.lock"),
                bzlmod: project
                    .backends
                    .iter()
                    .any(|backend| matches!(backend, model::Backend::Bazel))
                    .then(|| root.join("MODULE.bazel.lock")),
            },
        })?),
        Command::Project {
            action: Project::ExplainConfig { profile, backend },
        } => Ok(sink.success(settings::explain(
            &root,
            &project,
            profile.as_deref(),
            backend,
        )?)?),
        Command::Project {
            action: Project::Generate(options),
        } => Ok(sink.success(managed::execute(&root, project, options)?)?),
        Command::Project {
            action: Project::AddIgnore { check },
        } => Ok(sink.success(project_edit::add_ignore(&root, &project, check)?)?),
        Command::Project {
            action: Project::Feature { action },
        } => Ok(sink.success(project_edit::feature(&root, &project, action)?)?),
        Command::Project {
            action:
                Project::Resolve {
                    profile,
                    backend,
                    options,
                },
        } => {
            let overrides = project.parse_options(&options)?;
            Ok(sink.success(project.resolve(
                profile.as_deref(),
                backend.unwrap_or(project.backend),
                &overrides,
            )?)?)
        }
        Command::Project {
            action: Project::Profile {
                action: Profile::List,
            },
        } => Ok(sink.success(
            serde_json::json!({ "default": project.default_profile, "profiles": project.profiles }),
        )?),
        Command::Project {
            action: Project::Profile {
                action: Profile::Show { name },
            },
        } => {
            #[derive(Serialize)]
            struct Selection<'a> {
                name: &'a str,
                #[serde(flatten)]
                profile: &'a model::Profile,
            }
            let (name, profile) = project.profile(name.as_deref())?;
            Ok(sink.success(Selection { name, profile })?)
        }
        Command::Project {
            action: Project::Profile {
                action: Profile::Add(options),
            },
        } => Ok(sink.success(project_edit::add_profile(&root, &project, options)?)?),
        Command::Project {
            action:
                Project::Profile {
                    action: Profile::Default { name },
                },
        } => Ok(sink.success(project_edit::default_profile(&root, &project, &name)?)?),
        Command::Tool {
            action:
                Tool::Run {
                    profile,
                    timeout,
                    executable,
                    args,
                },
        } => {
            let (_, selected) = project.profile(profile.as_deref())?;
            let cancellation = process::Cancellation::from_console()?;
            let environment = if profile.is_some() {
                toolchain::activate(&root, &project.settings, selected, &cancellation)?.environment
            } else {
                BTreeMap::new()
            };
            let search_path = environment
                .get(std::ffi::OsStr::new("PATH"))
                .cloned()
                .unwrap_or_else(|| std::env::var_os("PATH"))
                .unwrap_or_default();
            let spec = process::CommandSpec {
                executable: process::find_executable_in(&executable, &root, &search_path)?,
                directory: root.clone(),
                args,
                environment,
                timeout: Duration::from_secs(timeout),
            };
            let output = spec
                .run(&root.join("build/almond/logs"), "tool-", &cancellation)?
                .require_success(&spec.executable)?;
            Ok(sink.success(output)?)
        }
    }
}

fn main() -> ExitCode {
    #[cfg(windows)]
    process::console_error_mode();
    let args: Vec<OsString> = std::env::args_os().collect();
    let mut output = output::Output::from_args(&args);
    let cli = match Cli::command()
        .color(clap::ColorChoice::Never)
        .try_get_matches_from(args)
        .and_then(|matches| Cli::from_arg_matches(&matches))
    {
        Ok(cli) => cli,
        Err(error) => {
            let code = error.exit_code();
            if let Err(failure) = output.cli_error(&error) {
                eprintln!("{failure}");
                return ExitCode::FAILURE;
            }
            return ExitCode::from(u8::try_from(code).unwrap_or(1));
        }
    };
    #[cfg(windows)]
    if let Command::CompilerDriver(options) = cli.command {
        std::process::exit(match bazel::msvc::execute(options) {
            Ok(code) => code,
            Err(error) => {
                eprintln!("{error}");
                1
            }
        });
    }
    if let Err(error) = output.selected(cli.format, cli.color, cli.command.operation()) {
        eprintln!("{error}");
        return ExitCode::FAILURE;
    }
    match run(cli, &output) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => match output.failure(error.as_ref()) {
            Ok(code) => ExitCode::from(code),
            Err(error) => {
                eprintln!("{error}");
                ExitCode::FAILURE
            }
        },
    }
}
