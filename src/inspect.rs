use crate::build;
use crate::model::ProjectSpec;
use crate::process::{Cancellation, CommandSpec};
use clap::Subcommand;
use serde_json::{Value, json};
use std::ffi::OsStr;
use std::path::{Path, PathBuf};
use std::time::Duration;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Subcommand)]
pub enum Command {
    /// Inspect executable headers, sections and imports.
    Binary { path: PathBuf },
    /// Inspect PDB metadata or native symbols.
    Symbols { path: PathBuf },
    /// Build the native IR inspection target.
    Ir {
        #[arg(long, default_value = "ir")]
        target: String,
        #[arg(long)]
        profile: Option<String>,
        #[arg(long)]
        offline: bool,
    },
}

impl Command {
    pub fn operation(&self) -> &'static str {
        match self {
            Self::Binary { .. } => "inspect.binary",
            Self::Symbols { .. } => "inspect.symbols",
            Self::Ir { .. } => "inspect.ir",
        }
    }
}

pub fn execute(root: &Path, project: &mut ProjectSpec, command: Command) -> Result<Value> {
    let (path, tool, flags) = match command {
        Command::Binary { path } => (
            path,
            "llvm-readobj",
            &["--file-headers", "--sections", "--coff-imports"][..],
        ),
        Command::Symbols { path }
            if path
                .extension()
                .and_then(OsStr::to_str)
                .is_some_and(|suffix| suffix.eq_ignore_ascii_case("pdb")) =>
        {
            (path, "llvm-pdbutil", &["dump", "-summary"][..])
        }
        Command::Symbols { path } => (path, "llvm-nm", &[][..]),
        Command::Ir {
            target,
            profile,
            offline,
        } => {
            let mut options = build::Options::default();
            options.target = Some(target);
            options.profile = profile;
            options.offline = offline;
            return Ok(serde_json::to_value(build::execute(
                root,
                project,
                build::Command::Project(options),
            )?)?);
        }
    };
    let path = dunce::canonicalize(root.join(path))?;
    if !path.is_file() {
        return Err(format!("expected a file at {}", path.display()).into());
    }
    let mut args = flags.iter().map(|arg| (*arg).into()).collect::<Vec<_>>();
    args.push(path.as_os_str().into());
    let spec = CommandSpec {
        executable: crate::toolchain::llvm_tool(root, &project.settings, tool)?,
        args,
        directory: root.into(),
        environment: Default::default(),
        timeout: Duration::from_secs(60),
    };
    let output = spec
        .run(
            &root.join("build/almond/logs"),
            &format!("inspect-{tool}-"),
            &Cancellation::from_console()?,
        )?
        .require_success(&spec.executable)?;
    Ok(json!({"path": path, "tool": spec.executable, "output": output}))
}
