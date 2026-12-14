pub(crate) mod diagnostic;
mod human;
use crate::process;
use clap::ValueEnum;
use diagnostic::find;
use serde::Serialize;
use serde_json::Value;
use std::collections::BTreeMap;
use std::ffi::OsString;
use std::io::{self, IsTerminal, Write};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Clone, Copy, PartialEq, Eq, ValueEnum)]
pub enum Format {
    Human,
    Json,
    Ndjson,
}

fn effective_format(requested: Option<Format>, stdout_is_terminal: bool) -> Option<Format> {
    requested.or(stdout_is_terminal.then_some(Format::Human))
}

#[derive(Clone, Copy, Default, PartialEq, Eq, ValueEnum)]
pub enum Color {
    #[default]
    Auto,
    Always,
    Never,
}

#[derive(Serialize)]
pub struct BuildEvent<'a> {
    schema_version: u32,
    event: &'a str,
    operation: &'a str,
    task_id: &'a str,
    target: Option<&'a str>,
    status: &'a str,
    diagnostic_code: Option<&'a str>,
    diagnostic: Option<&'a str>,
    artifacts: BTreeMap<&'a str, &'a str>,
    result: Option<&'a Value>,
}

pub struct Output {
    format: Option<Format>,
    color: Color,
    timestamp: String,
    operation: &'static str,
    target: Option<String>,
    ide_diagnostics: bool,
}

impl Output {
    pub fn from_args(args: &[OsString]) -> Self {
        let mut format = None;
        let mut color = Color::Auto;
        let mut target = None;
        let mut flags = args.iter().skip(1).map(|arg| arg.to_str()).peekable();
        while let Some(next) = flags.next() {
            let Some(arg) = next else { continue };
            if arg == "--" {
                break;
            }
            if let Some(value) = arg.strip_prefix("--format=").or_else(|| {
                if arg == "--format" {
                    flags.next().flatten()
                } else {
                    None
                }
            }) {
                format = Format::from_str(value, false).ok().or(format);
            } else if let Some(value) = arg.strip_prefix("--color=").or_else(|| {
                if arg == "--color" {
                    flags.next().flatten()
                } else {
                    None
                }
            }) {
                color = Color::from_str(value, false).unwrap_or(color);
            } else if let Some(value) = arg.strip_prefix("--target=").or_else(|| {
                if arg == "--target" {
                    flags.next().flatten()
                } else {
                    None
                }
            }) {
                target = Some(value.to_owned());
            }
        }
        Self {
            format,
            color,
            operation: "cli",
            ide_diagnostics: args
                .iter()
                .take_while(|a| *a != "--")
                .any(|a| a == "--ide-diagnostics"),
            target,
            timestamp: format!(
                "{}-{}",
                std::process::id(),
                SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .unwrap_or_default()
                    .as_nanos()
            ),
        }
    }

    pub fn selected(
        &mut self,
        format: Option<Format>,
        color: Color,
        operation: &'static str,
    ) -> io::Result<()> {
        self.format = effective_format(format, io::stdout().is_terminal());
        self.color = color;
        self.operation = operation;
        if self.format == Some(Format::Ndjson) {
            return self.event("operation_started", "running", None, None, None);
        }
        if self.format == Some(Format::Human) && io::stderr().is_terminal() {
            writeln!(io::stderr().lock(), "Running {operation}…")?;
        }
        Ok(())
    }

    pub fn success(&self, value: impl Serialize) -> io::Result<()> {
        self.success_with_backend(value, None)
    }

    pub fn success_with_backend(
        &self,
        value: impl Serialize,
        backend: Option<crate::model::Backend>,
    ) -> io::Result<()> {
        match self.format {
            None => self.write_json(&value, true),
            Some(Format::Json | Format::Ndjson) => {
                let result = serde_json::to_value(value)?;
                self.event("operation_finished", "ok", None, None, Some(&result))
            }
            Some(Format::Human) => {
                let data = serde_json::to_value(value)?;
                let mut output = io::stdout().lock();
                let status = if self.colored(io::stdout().is_terminal()) {
                    "\x1b[32mOK\x1b[0m"
                } else {
                    "OK"
                };
                writeln!(output, "{status}  {}", self.operation)?;
                human::summary(&mut output, self.operation, &data, backend)
            }
        }
    }

    pub fn watch_notice(
        &self,
        event: &'static str,
        result: &Value,
        diagnostic: Option<&(dyn std::error::Error + 'static)>,
    ) -> io::Result<()> {
        match self.format {
            Some(Format::Ndjson) => self.event(
                event,
                if diagnostic.is_some() { "failed" } else { "ok" },
                diagnostic.map(|_| "ALMOND-IDE-WATCH"),
                diagnostic.map(ToString::to_string).as_deref(),
                Some(result),
            ),
            Some(Format::Json) => Ok(()),
            _ => {
                let mut stderr = io::stderr().lock();
                if let Some(message) = diagnostic {
                    writeln!(
                        stderr,
                        "error[ALMOND-IDE-WATCH] ide.watch: {}",
                        diagnostic::headline(message)
                    )?;
                    diagnostic::explain(&mut stderr, message, false)?;
                    writeln!(stderr, "Still watching for changes.")
                } else {
                    writeln!(
                        stderr,
                        "{}  {}",
                        result["message"].as_str().unwrap_or("IDE watch"),
                        result["solution"].as_str().unwrap_or_default()
                    )
                }
            }
        }
    }

    pub fn cli_error(&self, error: &clap::Error) -> io::Result<()> {
        if self.machine() && error.use_stderr() {
            self.event(
                "operation_finished",
                "failed",
                Some("ALMOND-CLI-ARGUMENT"),
                Some(&error.to_string()),
                None,
            )
        } else if self.machine() {
            let result = serde_json::json!({"text": error.to_string()});
            self.event("cli_help", "ok", None, None, Some(&result))
        } else {
            error.print()
        }
    }

    pub fn failure(&self, error: &(dyn std::error::Error + 'static)) -> io::Result<u8> {
        let (status, code, exit, artifacts) = classify(error);
        if self.machine() {
            self.event(
                "operation_finished",
                status,
                Some(code),
                Some(&error.to_string()),
                Some(&artifacts),
            )?;
        } else {
            let mut output = io::stderr().lock();
            if self.format == Some(Format::Human) {
                let title = if self.colored(io::stderr().is_terminal()) {
                    "\x1b[31merror\x1b[0m"
                } else {
                    "error"
                };
                writeln!(
                    output,
                    "{title}[{code}] {}: {}",
                    self.operation,
                    diagnostic::headline(error)
                )?;
                diagnostic::explain(&mut output, error, self.ide_diagnostics)?;
            } else {
                writeln!(output, "{error}")?;
            }
        }
        Ok(exit)
    }

    fn event(
        &self,
        event: &str,
        status: &str,
        diagnostic_code: Option<&str>,
        diagnostic: Option<&str>,
        result: Option<&Value>,
    ) -> io::Result<()> {
        let target = result
            .and_then(|result| result.get("target"))
            .and_then(Value::as_str)
            .or(self.target.as_deref());
        let artifacts = result.map(paths).unwrap_or_default();
        self.write_json(
            &BuildEvent {
                schema_version: 1,
                event,
                operation: self.operation,
                task_id: &self.timestamp,
                target,
                status,
                diagnostic_code,
                diagnostic,
                artifacts,
                result,
            },
            false,
        )
    }

    fn machine(&self) -> bool {
        matches!(self.format, Some(Format::Json | Format::Ndjson))
    }

    fn colored(&self, terminal: bool) -> bool {
        match self.color {
            Color::Always => true,
            Color::Never => false,
            Color::Auto => terminal && std::env::var_os("NO_COLOR").is_none(),
        }
    }

    fn write_json(&self, value: &impl Serialize, pretty: bool) -> io::Result<()> {
        let mut output = io::stdout().lock();
        if pretty {
            serde_json::to_writer_pretty(&mut output, value)?;
        } else {
            serde_json::to_writer(&mut output, value)?;
        }
        writeln!(output)
    }
}

fn classify(error: &(dyn std::error::Error + 'static)) -> (&'static str, &'static str, u8, Value) {
    match find::<process::Error>(error) {
        Some(process::Error::Cancelled { logs, .. }) => (
            "cancelled",
            "ALMOND-PROCESS-CANCELLED",
            130,
            serde_json::json!({"logs": logs}),
        ),
        Some(process::Error::TimedOut { logs, .. }) => (
            "timed-out",
            "ALMOND-PROCESS-TIMEOUT",
            124,
            serde_json::json!({"logs": logs}),
        ),
        Some(process::Error::Failed {
            exit_code,
            stdout,
            stderr,
            ..
        }) => (
            "failed",
            "ALMOND-PROCESS-EXIT",
            1,
            serde_json::json!({"exit_code": exit_code, "stdout": stdout, "stderr": stderr}),
        ),
        _ => match find::<crate::managed::CheckError>(error) {
            Some(error) => ("failed", "ALMOND-MANAGED-STALE", 1, error.report.clone()),
            None if find::<crate::deps::review::Stale>(error).is_some() => (
                "failed",
                "ALMOND-DEPENDENCY-CANDIDATE-STALE",
                1,
                Value::Null,
            ),
            None => match find::<crate::conan::LockedGraph>(error) {
                Some(error) => (
                    "failed",
                    "ALMOND-CONAN-LOCK-STALE",
                    1,
                    serde_json::json!({"stdout": error.stdout, "stderr": error.stderr}),
                ),
                None => ("failed", "ALMOND-OPERATION", 1, Value::Null),
            },
        },
    }
}

fn paths(result: &Value) -> BTreeMap<&str, &str> {
    [
        ("solution", "/solution"),
        ("refresh_project", "/refresh_project"),
        ("compilation_database", "/compilation_database"),
        ("trace", "/trace"),
        ("etl", "/etl"),
        ("release", "/release"),
        ("manifest", "/manifest"),
        ("sbom", "/sbom"),
        ("archive", "/archive"),
        ("installed_prefix", "/installed_prefix"),
        ("stdout", "/stdout"),
        ("stderr", "/stderr"),
        ("logs", "/logs"),
        ("stdout", "/output/stdout"),
        ("stderr", "/output/stderr"),
        ("conan_graph", "/conan/graph"),
        ("conan_lock", "/conan/lockfile"),
    ]
    .into_iter()
    .filter_map(|(name, path)| {
        result
            .pointer(path)
            .and_then(Value::as_str)
            .map(|file| (name, file))
    })
    .collect()
}

#[cfg(test)]
mod tests {
    use super::{Format, effective_format};

    #[test]
    fn terminal_detection_only_applies_without_an_explicit_format() {
        assert!(effective_format(None, true) == Some(Format::Human));
        assert!(effective_format(None, false).is_none());
        for format in [Format::Human, Format::Json, Format::Ndjson] {
            assert!(effective_format(Some(format), true) == Some(format));
            assert!(effective_format(Some(format), false) == Some(format));
        }
    }
}
