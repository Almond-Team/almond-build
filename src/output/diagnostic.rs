use crate::{conan, managed, process};
use std::error::Error;
use std::fs::File;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::path::Path;

type Cause = dyn Error + 'static;

#[derive(Debug, thiserror::Error)]
#[error("{stage}: {source}")]
pub struct Context {
    stage: String,
    #[source]
    source: Box<Cause>,
}

pub fn context(stage: impl Into<String>, source: Box<Cause>) -> Box<Cause> {
    Box::new(Context {
        stage: stage.into(),
        source,
    })
}

#[derive(Debug, thiserror::Error)]
#[error("Conan preparation for profile {profile} ({policy}): {source}")]
pub struct Preparation {
    pub profile: String,
    pub policy: &'static str,
    #[source]
    pub source: Box<Cause>,
}

pub fn find<T: Error + 'static>(mut error: &Cause) -> Option<&T> {
    loop {
        if let Some(found) = error.downcast_ref::<T>() {
            return Some(found);
        }
        error = error.source()?;
    }
}

pub(super) fn headline(error: &Cause) -> String {
    if let Some(ctx) = error.downcast_ref::<Context>() {
        return format!("{}: {}", ctx.stage, headline(ctx.source.as_ref()));
    }
    if let Some(prep) = error.downcast_ref::<Preparation>() {
        return format!(
            "Conan preparation for profile {} ({}): {}",
            prep.profile,
            prep.policy,
            headline(prep.source.as_ref())
        );
    }
    if let Some(process::Error::Failed {
        executable,
        exit_code,
        ..
    }) = error.downcast_ref::<process::Error>()
    {
        let tool = executable
            .file_name()
            .unwrap_or(executable.as_os_str())
            .to_string_lossy();
        return match exit_code {
            Some(code) => format!("{tool} exited with code {code}"),
            None => format!("{tool} exited unsuccessfully"),
        };
    }
    error.to_string()
}

pub(super) fn explain(out: &mut impl Write, error: &Cause, reported: bool) -> io::Result<()> {
    if let Some(check) = find::<managed::CheckError>(error)
        && let Some(profiles) = check.report["profiles"].as_object()
    {
        for (profile, row) in profiles
            .iter()
            .filter(|(_, r)| r["prepared"] == false)
            .take(4)
        {
            for reason in ["missing", "edited"] {
                if let Some(paths) = row["inventory"][reason].as_array() {
                    for path in paths.iter().filter_map(|p| p.as_str()).take(3) {
                        writeln!(out, "  {profile}  {reason}  {path}")?;
                    }
                }
            }
        }
    }
    if let Some(process::Error::Io { logs, .. }) = find::<process::Error>(error) {
        let path = logs.join("debugger.log");
        if let Ok(file) = File::open(&path) {
            let mut excerpt = Excerpt::default();
            let _ = excerpt.scan(BufReader::new(file), false);
            for (_, line) in excerpt.lines {
                writeln!(out, "  {line}")?;
            }
            writeln!(out, "  Debugger  {}", path.display())?;
        }
    }
    let locked = find::<conan::LockedGraph>(error);
    let (stdout, stderr) = if let Some(lock) = locked {
        (&lock.stdout, &lock.stderr)
    } else if let Some(process::Error::Failed { stdout, stderr, .. }) =
        find::<process::Error>(error)
    {
        (stdout, stderr)
    } else {
        return Ok(());
    };
    let mut excerpt = Excerpt::default();
    for path in [stdout, stderr] {
        if let Ok(file) = File::open(path) {
            let _ = excerpt.scan(BufReader::new(file), reported);
        }
    }
    for (_, line) in &excerpt.lines {
        writeln!(out, "  {line}")?;
    }
    if locked.is_none()
        && excerpt.missing
        && !excerpt.lock
        && let Some(prep) = find::<Preparation>(error)
        && prep.policy == "--build=never"
    {
        writeln!(
            out,
            "  Building missing binaries is disabled. To prepare this profile, run almond deps sync --profile {} --build-missing",
            prep.profile
        )?;
    }
    writeln!(
        out,
        "  stdout  {}\n  stderr  {}",
        stdout.display(),
        stderr.display()
    )
}

#[derive(Default)]
struct Excerpt {
    lines: Vec<(u8, String)>,
    missing: bool,
    lock: bool,
}

fn sensitive(text: &str) -> bool {
    [
        "password",
        "passwd",
        "token",
        "secret",
        "api_key",
        "api-key",
        "apikey",
        "access_key",
        "authorization",
        "bearer ",
        "credential",
        "private key",
        "cookie",
        "signature=",
        "x-amz-",
        "proxy=",
        "pwd=",
        "client_key",
    ]
    .iter()
    .any(|key| text.contains(key))
        || (text.contains("://") && text.contains('@'))
}

/// Drop terminal control strings, including OSC hyperlinks. Never emit a prefix
/// of an overlong line, which could be part of a protected value.
pub(crate) fn safe_line(bytes: &[u8]) -> Option<String> {
    let line = String::from_utf8_lossy(bytes);
    let mut text = String::new();
    let mut chars = line.chars();
    while let Some(c) = chars.next() {
        match c {
            '\x1b' => match chars.next() {
                Some('[') => {
                    chars.by_ref().find(|c| ('@'..='~').contains(c));
                }
                Some(']' | 'P' | 'X' | '^' | '_') => {
                    while let Some(c) = chars.next() {
                        if c == '\x07' || (c == '\x1b' && chars.next() == Some('\\')) {
                            break;
                        }
                    }
                }
                _ => return None,
            },
            '\t' => text.push(' '),
            _ if c.is_control() => (),
            _ => text.push(c),
        }
    }
    let text = text.trim();
    (!text.is_empty() && !sensitive(&text.to_ascii_lowercase())).then(|| text.to_owned())
}

impl Excerpt {
    fn scan(&mut self, mut reader: impl BufRead, reported: bool) -> io::Result<()> {
        const LIMIT: u64 = 16 * 1024;
        let mut bytes = Vec::new();
        loop {
            bytes.clear();
            let n = (&mut reader).take(LIMIT).read_until(b'\n', &mut bytes)?;
            if n == 0 {
                break;
            }
            if n as u64 == LIMIT && !bytes.ends_with(b"\n") {
                reader.skip_until(b'\n')?;
                continue;
            }
            let Some(line) = safe_line(&bytes) else {
                continue;
            };
            let lower = line.to_ascii_lowercase();
            let missing =
                lower.contains("missing binary") || lower.contains("missing prebuilt package");
            let lock = lower.contains("not in lockfile");
            self.missing |= missing;
            self.lock |= lock;
            let source = lower.contains(": error ")
                || lower.contains(": error:")
                || lower.contains(": fatal error")
                || lower.contains("lnk1")
                || lower.contains("lnk2");
            if reported && crate::ide::diagnostics::diagnostic(&line, Path::new(".")).is_some() {
                continue;
            }
            let rank = if source || lower.contains("exception:") {
                5
            } else if missing || lock {
                4
            } else if lower.contains("error:") || lower.contains("undefined reference") {
                3
            } else if lower.contains("failed") || lower.contains("cannot ") {
                2
            } else {
                1
            };
            let shown: String = line.chars().take(360).collect();
            if self.lines.iter().any(|(_, s)| s == &shown) {
                continue;
            }
            if rank > 1 {
                self.lines.retain(|(score, _)| *score > 1);
            }
            if rank == 1 {
                if self.lines.iter().any(|(score, _)| *score > 1) {
                    continue;
                }
                self.lines.clear();
            }
            self.lines.push((rank, shown));
            self.lines
                .sort_by_key(|(score, _)| std::cmp::Reverse(*score));
            self.lines.truncate(4);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{fs, time::Duration};

    #[test]
    fn classification_survives_context_and_missing_logs() -> io::Result<()> {
        let temp = tempfile::tempdir()?;
        let logs = temp.path().join("unavailable");
        let executable = std::path::PathBuf::from("tool.exe");
        for (cause, code, expected) in [
            (
                process::Error::Cancelled {
                    executable: executable.clone(),
                    logs: logs.clone(),
                },
                130,
                "cancelled",
            ),
            (
                process::Error::TimedOut {
                    executable: executable.clone(),
                    logs: logs.clone(),
                    timeout: Duration::from_secs(3),
                },
                124,
                "timed-out",
            ),
            (
                process::Error::Failed {
                    executable,
                    exit_code: Some(9),
                    stdout: logs.clone(),
                    stderr: logs.clone(),
                },
                1,
                "failed",
            ),
        ] {
            let error = context("profile debug, target tool", Box::new(cause));
            let (status, _, exit, artifacts) = super::super::classify(error.as_ref());
            assert_eq!((status, exit), (expected, code));
            let mut out = Vec::new();
            explain(&mut out, error.as_ref(), false)?;
            if code == 1 {
                assert!(headline(error.as_ref()).contains("code 9"));
                assert_eq!(artifacts["stdout"], serde_json::json!(logs));
                assert!(String::from_utf8(out).unwrap().contains("unavailable"));
            }
        }
        Ok(())
    }

    #[test]
    fn two_streams_prioritize_causes_and_guard_values() -> io::Result<()> {
        let temp = tempfile::tempdir()?;
        let stdout = temp.path().join("stdout");
        let stderr = temp.path().join("stderr");
        fs::write(
            &stdout,
            format!(
                "{}\n\x1b[31mfoo.cpp(9): error C2079: incomplete\x1b[0m\n{}",
                "x".repeat(90000),
                "summary\n".repeat(1000)
            ),
        )?;
        fs::write(&stderr,b"Authorization: Bearer private\n\x1b]8;;https://hidden\x07ERROR: gtest/1.17.0: Build failed\xff\nerror: --password=secret123\n")?;
        let failure = Preparation {
            profile: "debug-tests".to_owned(),
            policy: "--build=never",
            source: Box::new(process::Error::Failed {
                executable: "conan.exe".into(),
                exit_code: Some(1),
                stdout,
                stderr: stderr.clone(),
            }),
        };
        let render = |reported| -> io::Result<String> {
            let mut out = Vec::new();
            explain(&mut out, &failure, reported)?;
            Ok(String::from_utf8(out).unwrap())
        };
        let text = render(false)?;
        assert!(text.contains("C2079") && text.contains("gtest/1.17.0") && text.len() < 1500);
        for bad in ["\x1b", "hidden", "secret123", "private", "summary"] {
            assert!(!text.contains(bad));
        }
        assert!(!render(true)?.contains("C2079"));
        fs::write(&stderr, "ERROR: Missing binary: gtest/1.17.0\n")?;
        assert!(render(false)?.contains("--profile debug-tests --build-missing"));
        fs::write(&stderr, "ERROR: dependency not in lockfile\n")?;
        assert!(!render(false)?.contains("--build-missing"));
        Ok(())
    }
}
