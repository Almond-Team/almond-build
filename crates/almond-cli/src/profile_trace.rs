mod report;

use crate::process::{self, Cancellation, CommandOutput, CommandSpec};
use crate::settings::Settings;
use crate::{release, storage, toolchain};
use clap::{Args, Subcommand};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::ffi::{OsStr, OsString};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Subcommand)]
pub enum Command {
    /// Record a workload with Windows Performance Recorder.
    Capture(Capture),
    /// Read a recorded ETL and export the sampled CPU stacks and thread waits.
    Report(Report),
}

impl Command {
    pub fn operation(&self) -> &'static str {
        match self {
            Self::Capture(_) => "perf.profile.capture",
            Self::Report(_) => "perf.profile.report",
        }
    }
}

#[derive(Args)]
pub struct Capture {
    #[arg(long)]
    binary: Option<PathBuf>,
    #[arg(long)]
    pdb: Option<PathBuf>,
    #[arg(long)]
    output: Option<PathBuf>,
    #[arg(long)]
    wpr: Option<PathBuf>,
    /// Built-in WPR profile or an absolute .wprp path followed by !ProfileName.
    #[arg(long, default_value = "CPU")]
    wpr_profile: String,
    #[arg(long, default_value_t = 600.0)]
    timeout: f64,
    /// Workload arguments, or explicit WPR arguments when --binary is absent.
    #[arg(last = true)]
    arguments: Vec<OsString>,
}

#[derive(Args)]
pub struct Report {
    #[arg(long)]
    record: PathBuf,
    #[arg(long)]
    output: PathBuf,
    #[arg(long)]
    xperf: Option<PathBuf>,
    #[arg(long)]
    html: bool,
}

#[derive(Deserialize, Serialize)]
struct Pdb {
    path: PathBuf,
    guid: String,
    age: u32,
    incremental: bool,
}

#[derive(Deserialize, Serialize)]
struct Record {
    trace: PathBuf,
    trace_sha256: String,
    executable: PathBuf,
    binary_sha256: String,
    pdb: Pdb,
    pdb_sha256: String,
    process_id: u32,
    exit_code: Option<i32>,
    working_directory: PathBuf,
}

pub fn execute(root: &Path, settings: &Settings, command: Command) -> Result<Value> {
    if !cfg!(windows) {
        return Err("WPR profiling requires Windows Performance Toolkit on Windows".into());
    }
    let cancellation = Cancellation::from_console()?;
    match command {
        Command::Capture(options) => capture(root, settings, options, &cancellation),
        Command::Report(options) => report::execute(root, options, &cancellation),
    }
}

fn capture(
    root: &Path,
    settings: &Settings,
    options: Capture,
    cancel: &Cancellation,
) -> Result<Value> {
    let wpr = process::find_executable(
        options
            .wpr
            .as_deref()
            .map(Path::as_os_str)
            .unwrap_or(OsStr::new("wpr.exe")),
        root,
    )?;
    let timeout = Duration::try_from_secs_f64(options.timeout)?;
    let Some(binary) = options.binary else {
        if options.arguments.is_empty() || options.pdb.is_some() || options.output.is_some() {
            return Err("select --binary for a workload, or pass WPR arguments after --".into());
        }
        let logs = storage::workspace_directory(root, Path::new("build/almond/logs"))?;
        let output = call(root, &logs, wpr, options.arguments, timeout, "wpr-", cancel)?;
        return Ok(serde_json::to_value(output)?);
    };
    let executable = dunce::canonicalize(root.join(binary))?;
    let symbol_path = dunce::canonicalize(
        options
            .pdb
            .map_or_else(|| executable.with_extension("pdb"), |path| root.join(path)),
    )?;
    let directory = if let Some(output) = options.output {
        let directory = root.join(output);
        fs::create_dir(&directory)?;
        directory
    } else {
        let parent = storage::workspace_directory(root, Path::new("build/perf"))?;
        tempfile::Builder::new()
            .prefix("wpr-")
            .tempdir_in(parent)?
            .keep()
    };
    let binary_sha256 = release::sha256(&executable)?;
    let pdb_sha256 = release::sha256(&symbol_path)?;
    let pdb = pdb_identity(root, &directory, settings, &executable, symbol_path, cancel)?;
    let status = call(
        root,
        &directory,
        wpr.clone(),
        ["-status".into()],
        Duration::from_secs(30),
        "wpr-status-",
        cancel,
    )?;
    if !fs::read_to_string(&status.stdout)?
        .to_ascii_lowercase()
        .contains("not recording")
    {
        return Err(format!(
            "WPR is already recording or its status is unrecognized: {}",
            status.stdout.display()
        )
        .into());
    }
    call(
        root,
        &directory,
        wpr.clone(),
        [
            "-start".into(),
            options.wpr_profile.into(),
            "-filemode".into(),
            "-recordtempto".into(),
            directory.as_os_str().into(),
        ],
        Duration::from_secs(90),
        "wpr-start-",
        cancel,
    )?;
    let workload = CommandSpec {
        executable: executable.clone(),
        args: options.arguments,
        directory: root.to_owned(),
        environment: BTreeMap::new(),
        timeout,
    }
    .run(&directory, "workload-", cancel);
    let cleanup = Cancellation::default();
    let trace = directory.join("cpu.etl");
    if let Err(error) = call(
        root,
        &directory,
        wpr.clone(),
        ["-stop".into(), trace.as_os_str().into()],
        Duration::from_secs(120),
        "wpr-stop-",
        &cleanup,
    ) {
        call(
            root,
            &directory,
            wpr,
            ["-cancel".into()],
            Duration::from_secs(30),
            "wpr-cancel-",
            &cleanup,
        )
        .map_err(|cleanup_error| {
            format!("{error}; could not cancel the WPR session: {cleanup_error}")
        })?;
        return Err(error);
    }
    let workload = workload?;
    if release::sha256(&executable)? != binary_sha256 || release::sha256(&pdb.path)? != pdb_sha256 {
        return Err("the EXE or PDB changed during WPR recording".into());
    }
    let record = Record {
        trace_sha256: release::sha256(&trace)?,
        trace,
        executable: executable.clone(),
        binary_sha256,
        pdb,
        pdb_sha256,
        process_id: workload.process_id,
        exit_code: workload.exit_code,
        working_directory: root.to_owned(),
    };
    let path = directory.join("wpr.json");
    storage::write_if_changed(&path, &serde_json::to_vec_pretty(&record)?)?;
    let status = workload.require_success(&executable)?;
    Ok(json!({"record": path, "exit_code": status.exit_code, "workload": status}))
}

fn pdb_identity(
    root: &Path,
    logs: &Path,
    settings: &Settings,
    exe: &Path,
    path: PathBuf,
    cancel: &Cancellation,
) -> Result<Pdb> {
    let timeout = Duration::from_secs(30);
    let read = call(
        root,
        logs,
        toolchain::llvm_tool(root, settings, "llvm-readobj")?,
        ["--coff-debug-directory".into(), exe.as_os_str().into()],
        timeout,
        "codeview-",
        cancel,
    )?;
    let dump = call(
        root,
        logs,
        toolchain::llvm_tool(root, settings, "llvm-pdbutil")?,
        ["dump".into(), "-summary".into(), path.as_os_str().into()],
        timeout,
        "symbols-",
        cancel,
    )?;
    let codeview = fs::read_to_string(read.stdout)?;
    let summary = fs::read_to_string(dump.stdout)?;
    let identity = |text: &str, guid, age| -> Result<(String, u32)> {
        let guid = field(text, guid)?
            .trim_matches(['{', '}'])
            .to_ascii_lowercase();
        Ok((guid, field(text, age)?.parse()?))
    };
    let (guid, age) = identity(&summary, "GUID", "Age")?;
    let (binary_guid, binary_age) = identity(&codeview, "PDBGUID", "PDBAge")?;
    if binary_guid != guid || binary_age != age {
        return Err(format!("PDB {} does not match {}", path.display(), exe.display()).into());
    }
    if field(&summary, "Has Debug Info")? != "true"
        || field(&summary, "Is incrementally linked")? != "false"
    {
        return Err("expected a full PDB from a nonincremental link".into());
    }
    Ok(Pdb {
        path,
        guid,
        age,
        incremental: false,
    })
}

fn field<'a>(content: &'a str, key: &str) -> Result<&'a str> {
    content
        .lines()
        .filter_map(|line| line.trim().split_once(':'))
        .find_map(|(label, value)| (label == key).then(|| value.trim()))
        .ok_or_else(|| format!("no {key} in PDB metadata").into())
}

fn call(
    root: &Path,
    logs: &Path,
    executable: PathBuf,
    args: impl IntoIterator<Item = OsString>,
    timeout: Duration,
    label: &str,
    cancel: &Cancellation,
) -> Result<CommandOutput> {
    let command = CommandSpec {
        executable,
        args: args.into_iter().collect(),
        directory: root.to_owned(),
        environment: BTreeMap::new(),
        timeout,
    };
    Ok(command
        .run(logs, label, cancel)?
        .require_success(&command.executable)?)
}
