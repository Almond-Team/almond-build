use crate::process::{self, Cancellation, CommandOutput, CommandSpec};
use crate::storage::{workspace_directory, write_if_changed};
use clap::Subcommand;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::ffi::{OsStr, OsString};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Subcommand)]
pub enum Command {
    /// List qualification harnesses available in this checkout.
    List,
    /// Show the selected harness's own options and requirements.
    Show {
        /// Scenario ID from qualify list.
        scenario: String,
        /// Python used by the repository's test harness.
        #[arg(long)]
        python: Option<PathBuf>,
    },
    /// Execute a repository test harness and save its result receipt.
    Run {
        /// Scenario ID from qualify list.
        scenario: String,
        /// Python used by the repository's test harness.
        #[arg(long)]
        python: Option<PathBuf>,
        /// Arguments passed directly to the harness after --.
        #[arg(last = true, value_name = "ARG")]
        arguments: Vec<OsString>,
    },
    /// Read saved qualification receipts.
    Report,
}

impl Command {
    pub fn operation(&self) -> &'static str {
        match self {
            Self::List => "qualify.list",
            Self::Show { .. } => "qualify.show",
            Self::Run { .. } => "qualify.run",
            Self::Report => "qualify.report",
        }
    }
}

pub fn execute(start: &Path, command: Command) -> Result<Value> {
    let start = dunce::canonicalize(start)?;
    let root = start
        .ancestors()
        .find(|path| path.join("tests/qualification/verify_windows.py").is_file())
        .ok_or("qualification requires the Almond Build checkout; select it with --workspace")?;
    let mut scenarios = BTreeMap::new();
    for entry in fs::read_dir(root.join("tests/qualification"))? {
        let entry = entry?;
        if !entry.file_type()?.is_file() {
            continue;
        }
        let name = entry.file_name();
        if let Some(id) = name
            .to_str()
            .and_then(|name| name.strip_prefix("verify_"))
            .and_then(|name| name.strip_suffix(".py"))
        {
            scenarios.insert(
                id.replace('_', "-"),
                entry.path().strip_prefix(root)?.to_owned(),
            );
        }
    }
    let (scenario, python, arguments) = match command {
        Command::List => return Ok(serde_json::to_value(scenarios)?),
        Command::Report => return report(root),
        Command::Show { scenario, python } => (scenario, python, None),
        Command::Run {
            scenario,
            python,
            arguments,
        } => (scenario, python, Some(arguments)),
    };
    let entry = scenarios
        .get(&scenario)
        .ok_or_else(|| format!("unknown qualification scenario {scenario:?}; use qualify list"))?;
    let python = match python {
        Some(path) => root.join(path).into_os_string(),
        None => {
            let environment = root.join(if cfg!(windows) {
                ".venv/Scripts/python.exe"
            } else {
                ".venv/bin/python"
            });
            if environment.is_file() {
                environment.into_os_string()
            } else {
                OsString::from("python")
            }
        }
    };
    let executable = process::find_executable(&python, root)?;
    let cancellation = Cancellation::from_console()?;
    let help = invoke(
        root,
        &executable,
        entry,
        ["--help".into()],
        Duration::from_secs(30),
        &cancellation,
    )?
    .require_success(&executable)?;
    let options = fs::read_to_string(&help.stdout)?;
    let Some(mut arguments) = arguments else {
        return Ok(json!({"scenario":scenario,"path": entry, "help":options, "output":help}));
    };
    let results = workspace_directory(root, Path::new("build/qualify"))?;
    let run = tempfile::Builder::new()
        .prefix("run-")
        .tempdir_in(results)?
        .keep();
    let mut output = None;
    for flag in ["--work", "--output"] {
        if let Some(value) = argument_value(&arguments, flag) {
            output = Some(root.join(value));
            break;
        }
    }
    if output.is_none()
        && let Some(flag) = ["--work", "--output"].into_iter().find(|flag| {
            options.lines().any(|line| {
                line.trim_start()
                    .strip_prefix(flag)
                    .is_some_and(|tail| tail.starts_with(' '))
            })
        })
    {
        let path = run.join(&flag[2..]);
        let boundary = arguments
            .iter()
            .position(|argument| argument == "--")
            .unwrap_or(arguments.len());
        arguments.splice(boundary..boundary, [flag.into(), path.as_os_str().into()]);
        output = Some(path);
    }
    let result = invoke(
        root,
        &executable,
        entry,
        arguments,
        Duration::from_secs(3600),
        &cancellation,
    )?;
    let receipt_path = run.join("result.json");
    let device_status = if result.success && scenario == "hip-sdk" {
        output
            .as_ref()
            .and_then(|path| fs::read(path.join("hip-sdk.json")).ok())
            .and_then(|bytes| serde_json::from_slice::<Value>(&bytes).ok())
            .and_then(|report| report["device_query"]["status"].as_str().map(str::to_owned))
    } else {
        None
    };
    let status = if result.success {
        device_status
            .as_deref()
            .unwrap_or(if scenario == "hip-sdk" {
                "unverified"
            } else {
                "passed"
            })
    } else {
        "failed"
    };
    let receipt = json!({"scenario":scenario, "status":status,
        "exit_code":result.exit_code, "stdout":result.stdout, "stderr":result.stderr, "output":output,
        "receipt":receipt_path});
    write_if_changed(&receipt_path, &serde_json::to_vec_pretty(&receipt)?)?;
    result.require_success(&executable)?;
    Ok(receipt)
}

fn argument_value<'a>(arguments: &'a [OsString], flag: &str) -> Option<&'a OsStr> {
    let prefix = format!("{flag}=");
    let mut items = arguments.iter();
    while let Some(value) = items.next() {
        if value == "--" {
            break;
        }
        if value == flag {
            return items.next().map(OsString::as_os_str);
        }
        if let Some(value) = value.to_str().and_then(|value| value.strip_prefix(&prefix)) {
            return Some(OsStr::new(value));
        }
    }
    None
}

fn report(root: &Path) -> Result<Value> {
    let results = root.join("build/qualify");
    let mut paths = Vec::new();
    if results.is_dir() {
        for entry in fs::read_dir(results)? {
            let entry = entry?;
            if entry.file_type()?.is_dir() && entry.path().join("result.json").is_file() {
                paths.push(entry.path().join("result.json"));
            }
        }
    }
    paths.sort_unstable();
    let reports = paths
        .into_iter()
        .map(|path| Ok(serde_json::from_slice::<Value>(&fs::read(path)?)?))
        .collect::<Result<Vec<_>>>()?;
    Ok(json!(reports))
}

fn invoke(
    root: &Path,
    executable: &Path,
    script: &Path,
    arguments: impl IntoIterator<Item = OsString>,
    timeout: Duration,
    cancellation: &Cancellation,
) -> Result<CommandOutput> {
    let mut args = vec![OsString::from("-B"), root.join(script).into_os_string()];
    args.extend(arguments);
    let spec = CommandSpec {
        executable: executable.to_owned(),
        directory: root.to_owned(),
        args,
        environment: BTreeMap::from([("PYTHONUTF8".into(), Some("1".into()))]),
        timeout,
    };
    Ok(spec.run(&root.join("build/almond/logs"), "qualify-", cancellation)?)
}
