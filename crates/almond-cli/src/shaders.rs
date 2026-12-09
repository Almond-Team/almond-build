use crate::build;
use crate::model::{Backend, ProjectSpec};
use crate::process::{self, Cancellation, CommandOutput, CommandSpec};
use crate::storage::{publish, workspace_directory};
use clap::Args;
use serde::Serialize;
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::{OsStr, OsString};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

const TARGET_ENV: &str = "vulkan1.2";
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Args)]
pub struct Options {
    /// Build an exact shader target declared by the selected backend.
    #[arg(long, conflicts_with = "source")]
    target: Option<String>,
    #[arg(long)]
    profile: Option<String>,
    #[arg(long)]
    backend: Option<Backend>,
    #[arg(long)]
    offline: bool,
    /// Select entry-point files under shaders/. Without this flag, scan that directory.
    #[arg(long)]
    source: Vec<PathBuf>,
    #[arg(long, default_value = "main")]
    entry: String,
    #[arg(long)]
    stage: Option<String>,
    #[arg(long)]
    vulkan_sdk: Option<PathBuf>,
    #[arg(long, conflicts_with = "dxc")]
    slangc: Option<PathBuf>,
    #[arg(long)]
    dxc: Option<PathBuf>,
    #[arg(long)]
    spirv_val: Option<PathBuf>,
}

#[derive(Clone, Copy)]
enum Language {
    Slang,
    Hlsl,
}

impl Language {
    fn for_path(path: &Path) -> Option<Self> {
        let suffix = path.extension()?.to_str()?;
        if suffix.eq_ignore_ascii_case("slang") {
            Some(Self::Slang)
        } else if suffix.eq_ignore_ascii_case("hlsl") {
            Some(Self::Hlsl)
        } else {
            None
        }
    }

    fn compiler(self, options: &Options) -> Result<(&'static str, Option<&Path>)> {
        match self {
            Self::Slang if options.dxc.is_some() => Err("a .slang file requires slangc".into()),
            Self::Hlsl if options.slangc.is_some() => Err("a .hlsl file requires dxc".into()),
            Self::Hlsl
                if options
                    .stage
                    .as_deref()
                    .is_some_and(|stage| stage != "compute") =>
            {
                Err("the DXC path supports compute shaders".into())
            }
            Self::Slang => Ok(("slangc", options.slangc.as_deref())),
            Self::Hlsl => Ok(("dxc", options.dxc.as_deref())),
        }
    }

    fn arguments(self, options: &Options, source: &Path, output: &Path) -> Vec<OsString> {
        match self {
            Self::Slang => {
                let mut args = vec![
                    source.as_os_str().into(),
                    "-entry".into(),
                    options.entry.as_str().into(),
                    "-target".into(),
                    "spirv".into(),
                    "-profile".into(),
                    "spirv_1_5".into(),
                    "-emit-spirv-directly".into(),
                ];
                if let Some(stage) = &options.stage {
                    args.extend(["-stage".into(), stage.into()]);
                }
                args.extend(["-o".into(), output.as_os_str().into()]);
                args
            }
            Self::Hlsl => vec![
                "-spirv".into(),
                format!("-fspv-target-env={TARGET_ENV}").into(),
                "-E".into(),
                options.entry.as_str().into(),
                "-T".into(),
                "cs_6_0".into(),
                "-Fo".into(),
                output.as_os_str().into(),
                source.as_os_str().into(),
            ],
        }
    }
}

#[derive(Serialize)]
struct Artifact {
    source: PathBuf,
    spirv: PathBuf,
    compile: CommandOutput,
    validate: CommandOutput,
}

pub fn execute(root: &Path, project: &mut ProjectSpec, options: Options) -> Result<Value> {
    if let Some(target) = options.target {
        let mut build_options = build::Options::default();
        build_options.target = Some(target);
        build_options.profile = options.profile;
        build_options.backend = options.backend;
        build_options.offline = options.offline;
        return Ok(serde_json::to_value(build::execute(
            root,
            project,
            build::Command::Project(build_options),
        )?)?);
    }
    let shaders = dunce::canonicalize(root.join("shaders"))
        .map_err(|error| format!("cannot open the workspace shaders directory: {error}; use --target for a backend shader target"))?;
    if !shaders.starts_with(root) {
        return Err("the shaders directory must be inside the workspace".into());
    }
    let sources = sources(&shaders, &options.source)?;
    let sdk = options
        .vulkan_sdk
        .clone()
        .or_else(|| std::env::var_os("VULKAN_SDK").map(Into::into))
        .map(|path| root.join(path).join("Bin"));
    let validator = tool(
        root,
        "spirv-val",
        options.spirv_val.as_deref(),
        sdk.as_deref(),
    )?;
    let cancellation = Cancellation::from_console()?;
    let _guard = build::workspace_lock(root, &cancellation)?;
    let output = workspace_directory(root, Path::new("build/shaders"))?;
    let stage = tempfile::tempdir_in(&output)?;
    let mut artifacts = Vec::new();
    for (index, source) in sources.into_iter().enumerate() {
        let language = Language::for_path(&source).expect("shader selection validated the suffix");
        let (name, configured) = language.compiler(&options)?;
        let compiler = tool(root, name, configured, sdk.as_deref())?;
        let pending = stage.path().join(format!("{index}.spv"));
        let directory = source.parent().expect("a shader has a parent directory");
        let compile = run(
            root,
            directory,
            compiler,
            language.arguments(&options, &source, &pending),
            "shader-compile-",
            &cancellation,
        )?;
        let validate = run(
            root,
            directory,
            validator.clone(),
            vec![
                "--target-env".into(),
                TARGET_ENV.into(),
                pending.as_os_str().into(),
            ],
            "spirv-validate-",
            &cancellation,
        )?;
        let mut relative = source.strip_prefix(&shaders)?.as_os_str().to_os_string();
        relative.push(".spv");
        artifacts.push((
            Artifact {
                source,
                spirv: output.join(relative),
                compile,
                validate,
            },
            pending,
        ));
    }
    let mut published = Vec::new();
    for (artifact, pending) in artifacts {
        publish(
            root,
            &artifact.spirv.with_extension("almond.json"),
            BTreeMap::from([(artifact.spirv.clone(), fs::read(pending)?)]),
        )?;
        published.push(artifact);
    }
    Ok(
        json!({"directory": output, "sources": published.iter().map(|row| &row.source).collect::<Vec<_>>(), "artifacts": published}),
    )
}

fn sources(root: &Path, requested: &[PathBuf]) -> Result<BTreeSet<PathBuf>> {
    let mut files = BTreeSet::new();
    if requested.is_empty() {
        for entry in walkdir::WalkDir::new(root) {
            let entry = entry?;
            if entry.file_type().is_file() && Language::for_path(entry.path()).is_some() {
                files.insert(entry.into_path());
            }
        }
    } else {
        for source in requested {
            let source = dunce::canonicalize(root.join(source))?;
            if !source.starts_with(root)
                || !source.is_file()
                || Language::for_path(&source).is_none()
            {
                return Err(format!(
                    "expected a .slang or .hlsl entry-point file under {}: {}",
                    root.display(),
                    source.display()
                )
                .into());
            }
            files.insert(source);
        }
    }
    if files.is_empty() {
        return Err(format!("no shader sources under {}", root.display()).into());
    }
    Ok(files)
}

fn tool(root: &Path, name: &str, configured: Option<&Path>, sdk: Option<&Path>) -> Result<PathBuf> {
    if let Some(path) = configured {
        return Ok(process::find_executable(root.join(path).as_os_str(), root)?);
    }
    if let Some(directory) = sdk {
        let candidate = directory.join(if cfg!(windows) {
            format!("{name}.exe")
        } else {
            name.into()
        });
        if candidate.is_file() {
            return Ok(process::find_executable(candidate.as_os_str(), root)?);
        }
    }
    Ok(process::find_executable(OsStr::new(name), root)?)
}

fn run(
    root: &Path,
    directory: &Path,
    executable: PathBuf,
    args: Vec<OsString>,
    label: &str,
    cancellation: &Cancellation,
) -> Result<CommandOutput> {
    let spec = CommandSpec {
        executable,
        directory: directory.into(),
        args,
        environment: BTreeMap::new(),
        timeout: Duration::from_secs(60),
    };
    Ok(spec
        .run(&root.join("build/almond/logs"), label, cancellation)?
        .require_success(&spec.executable)?)
}
