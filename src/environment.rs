use crate::model::{Backend, Mode, Profile};
use crate::process::{self, Cancellation};
use crate::settings::{Settings, Tool, ToolPaths};
use clap::{Args, Subcommand};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::ffi::OsString;
use std::path::Path;
use std::time::Duration;

mod provision;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Subcommand)]
pub enum Command {
    /// Find installed tools without downloading or activating them.
    Tools(Options),
    /// Validate the selected compiler, SDK and installed tools.
    Doctor(Options),
    /// Validate the toolchain and prepare pinned builder executables in the workspace.
    Setup {
        #[command(flatten)]
        options: Options,
        /// Use only already installed or cached executables.
        #[arg(long)]
        offline: bool,
    },
}

#[derive(Args)]
pub struct Options {
    /// Use the profile's platform and compiler settings.
    #[arg(long)]
    profile: Option<String>,
    /// Select the build backend. The workspace supplies the default.
    #[arg(long)]
    backend: Option<Backend>,
}

pub fn execute(start: &Path, tools: ToolPaths, command: Command) -> Result<Value> {
    let (doctor, setup, options) = match command {
        Command::Tools(options) => (false, None, options),
        Command::Doctor(options) => (true, None, options),
        Command::Setup { options, offline } => (true, Some(offline), options),
    };
    let start = dunce::canonicalize(start)?;
    let project_root = crate::manifest::discover(&start).ok();
    let root = project_root.as_deref().unwrap_or(&start);
    let mut project = project_root
        .as_ref()
        .map(|root| crate::manifest::read(root))
        .transpose()?;
    let fallback_profile = Profile {
        compiler: Default::default(),
        cppstd: 20,
        mode: Mode::Debug,
        runtime: None,
        options: Default::default(),
    };
    let default = Settings {
        cli: tools.clone(),
        ..Default::default()
    };
    let (settings, profile, name, backend) = match &mut project {
        Some(project) => {
            project.settings.cli = tools;
            let backend = options.backend.unwrap_or(project.backend);
            if !project.backends.contains(&backend) {
                return Err("the requested backend is not enabled for this workspace".into());
            }
            let (name, profile) = project.profile(options.profile.as_deref())?;
            (&project.settings, profile, name, backend)
        }
        None => {
            if options.profile.is_some() {
                return Err("select a profile from an existing workspace".into());
            }
            (
                &default,
                &fallback_profile,
                "debug",
                options.backend.unwrap_or_default(),
            )
        }
    };
    let cancellation = doctor.then(Cancellation::from_console).transpose()?;
    let active = if let Some(cancellation) = &cancellation {
        let active = crate::toolchain::activate(root, settings, profile, cancellation)?;
        let msbuild = active.msvc.require_msbuild()?;
        Some(
            json!({"msvc": active.msvc.driver, "visual_studio": active.msvc.installation,
                "visual_studio_version": active.msvc.version, "msbuild": msbuild, "sdk": active.sdk,
                "clang_cl": active.clang.map(|clang| clang.driver), "environment_keys": active.environment.keys().filter_map(|name| name.to_str()).collect::<Vec<_>>() }),
        )
    } else {
        None
    };
    let builder = match backend {
        Backend::Xmake => ("xmake", Tool::Xmake),
        Backend::Bazel => ("bazel", Tool::Bazel),
    };
    let mut discovered = BTreeMap::new();
    for (name, tool) in [("conan", Tool::Conan), builder] {
        let candidate = settings
            .tool(tool, root)
            .expect("build tools have defaults");
        let found = if let Some(offline) = setup {
            Ok(provision::ensure(
                root,
                name,
                candidate,
                offline,
                cancellation.as_ref().expect("setup cancellation"),
            )?)
        } else {
            process::find_executable(candidate.value.as_os_str(), root)
        };
        if doctor && let Err(error) = &found {
            return Err(format!("{name}: {error}").into());
        }
        discovered.insert(name, found.ok());
    }
    Ok(json!({"profile": name, "backend": backend, "tools": discovered, "windows": active}))
}

pub fn cached_builder(root: &Path, name: &str) -> Option<std::path::PathBuf> {
    provision::cache_path(root, name)
        .ok()
        .flatten()
        .filter(|path| path.is_file())
}

pub fn pinned_versions() -> Result<BTreeMap<String, String>> {
    #[derive(serde::Deserialize)]
    struct Pin {
        version: String,
    }

    #[derive(serde::Deserialize)]
    struct Manifest {
        tools: BTreeMap<String, Pin>,
        optional_tools: BTreeMap<String, Pin>,
        quality_tools: BTreeMap<String, Pin>,
    }
    let pins: Manifest =
        serde_json::from_str(include_str!("../resources/config/windows-tools.json"))?;
    Ok(pins
        .tools
        .into_iter()
        .chain(pins.optional_tools)
        .chain(pins.quality_tools)
        .map(|(name, pin)| (name, pin.version))
        .collect())
}

pub fn compiler_cache(root: &Path) -> Result<Value> {
    let pins = pinned_versions()?;
    let cancellation = Cancellation::from_console()?;
    let mut caches = BTreeMap::new();
    for (name, variable) in [
        ("sccache", "ALMOND_SCCACHE_PATH"),
        ("ccache", "ALMOND_CCACHE_PATH"),
    ] {
        let configured = std::env::var_os(variable);
        let tool = process::find_executable(
            &configured.clone().unwrap_or_else(|| OsString::from(name)),
            root,
        );
        let tool = match tool {
            Ok(tool) => tool,
            Err(error) if configured.is_some() => return Err(error.into()),
            Err(_) => {
                caches.insert(name, json!({"available": false, "version": pins.get(name)}));
                continue;
            }
        };
        let spec = process::CommandSpec {
            executable: tool,
            directory: root.into(),
            args: vec!["--show-stats".into()],
            environment: Default::default(),
            timeout: Duration::from_secs(30),
        };
        let output = spec
            .run(
                &root.join("build/almond/logs"),
                "compiler-cache-",
                &cancellation,
            )?
            .require_success(&spec.executable)?;
        caches.insert(
            name,
            json!({"available":true, "path":spec.executable, "version":pins.get(name),
            "statistics":std::fs::read_to_string(&output.stdout)?, "output":output}),
        );
    }
    Ok(json!(caches))
}

pub fn bencher(
    root: &Path,
    offline: bool,
    cancellation: &Cancellation,
) -> Result<std::path::PathBuf> {
    provision::ensure(
        root,
        "bencher",
        crate::settings::Setting::from_environment("ALMOND_BENCHER_PATH", "bencher"),
        offline,
        cancellation,
    )
}
