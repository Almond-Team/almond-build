use process_wrap::std::{ChildWrapper, CommandWrap};
use serde::Serialize;
use std::collections::BTreeMap;
use std::ffi::{OsStr, OsString};
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::process::{ExitStatus, Stdio};
use std::sync::{
    Arc, OnceLock,
    atomic::{AtomicBool, Ordering},
};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};
use thiserror::Error;

const POLL_INTERVAL: Duration = Duration::from_millis(20);

#[cfg(windows)]
pub fn console_error_mode() {
    use windows_sys::Win32::System::Diagnostics::Debug::{
        GetErrorMode, SEM_FAILCRITICALERRORS, SEM_NOGPFAULTERRORBOX, SetErrorMode,
    };

    // Set this once at CLI startup so launched build tools inherit console error handling.
    unsafe { SetErrorMode(GetErrorMode() | SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX) };
}

pub fn editor_command(program: &Path) -> std::process::Command {
    let command = std::process::Command::new(program);
    #[cfg(windows)]
    let command = {
        use std::os::windows::process::CommandExt;
        use windows_sys::Win32::System::Threading::CREATE_DEFAULT_ERROR_MODE;
        let mut command = command;
        command.creation_flags(CREATE_DEFAULT_ERROR_MODE);
        command
    };
    command
}

#[derive(Clone, Default)]
pub struct Cancellation(Arc<AtomicBool>);

impl Cancellation {
    pub fn from_console() -> Result<Self, Arc<ctrlc::Error>> {
        static CONSOLE: OnceLock<Result<Cancellation, Arc<ctrlc::Error>>> = OnceLock::new();
        CONSOLE
            .get_or_init(|| {
                let cancellation = Self::default();
                let signal = cancellation.clone();
                ctrlc::set_handler(move || signal.cancel()).map_err(Arc::new)?;
                Ok(cancellation)
            })
            .clone()
    }

    fn cancel(&self) {
        self.0.store(true, Ordering::Relaxed);
    }

    pub fn requested(&self) -> bool {
        self.0.load(Ordering::Relaxed)
    }
}

#[derive(Debug)]
pub struct CommandSpec {
    pub executable: PathBuf,
    pub args: Vec<OsString>,
    pub directory: PathBuf,
    pub environment: BTreeMap<OsString, Option<OsString>>,
    pub timeout: Duration,
}

#[derive(Debug, serde::Deserialize, Serialize)]
pub struct CommandOutput {
    #[serde(default)]
    pub process_id: u32,
    pub success: bool,
    pub exit_code: Option<i32>,
    pub elapsed_ms: u128,
    pub stdout: PathBuf,
    pub stderr: PathBuf,
}

impl CommandOutput {
    pub fn require_success(self, executable: &Path) -> Result<Self, Error> {
        if self.success {
            Ok(self)
        } else {
            Err(Error::Failed {
                executable: executable.to_owned(),
                exit_code: self.exit_code,
                stdout: self.stdout,
                stderr: self.stderr,
            })
        }
    }
}

#[derive(Debug, Error)]
pub enum Error {
    #[error("executable {0:?} was not found on PATH or at the specified path")]
    NotFound(OsString),
    #[error("{0} is a Windows batch file; configure the tool's executable path")]
    BatchFile(PathBuf),
    #[error("{executable}: {source}; logs: {logs}")]
    Io {
        executable: PathBuf,
        logs: PathBuf,
        source: io::Error,
    },
    #[error("{executable} was cancelled; logs: {logs}")]
    Cancelled { executable: PathBuf, logs: PathBuf },
    #[error("{executable} exceeded {timeout:?}; logs: {logs}")]
    TimedOut {
        executable: PathBuf,
        timeout: Duration,
        logs: PathBuf,
    },
    #[error(
        "{executable} exited unsuccessfully (code {exit_code:?}); stdout: {stdout}; stderr: {stderr}"
    )]
    Failed {
        executable: PathBuf,
        exit_code: Option<i32>,
        stdout: PathBuf,
        stderr: PathBuf,
    },
}

pub fn find_executable(program: &OsStr, directory: &Path) -> Result<PathBuf, Error> {
    find_executable_in(
        program,
        directory,
        &std::env::var_os("PATH").unwrap_or_default(),
    )
}

pub fn find_executable_in(
    program: &OsStr,
    directory: &Path,
    search_path: &OsStr,
) -> Result<PathBuf, Error> {
    let path = Path::new(program);
    if path.components().count() > 1 || path.is_absolute() {
        return use_executable(directory.join(path))
            .unwrap_or_else(|| Err(Error::NotFound(program.to_owned())));
    }
    let mut batch = None;
    for member in std::env::split_paths(search_path) {
        let candidate = directory.join(member).join(path);
        let variants = if cfg!(windows) && candidate.extension().is_none() {
            vec![
                candidate.with_extension("exe"),
                candidate.with_extension("com"),
                candidate.with_extension("cmd"),
                candidate.with_extension("bat"),
            ]
        } else {
            vec![candidate]
        };
        for variant in variants {
            match use_executable(variant) {
                Some(Ok(executable)) => return Ok(executable),
                Some(Err(error)) => batch.get_or_insert(error),
                None => continue,
            };
        }
    }
    Err(batch.unwrap_or_else(|| Error::NotFound(program.to_owned())))
}

fn use_executable(path: PathBuf) -> Option<Result<PathBuf, Error>> {
    let metadata = path.metadata().ok()?;
    if !metadata.is_file() {
        return None;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if metadata.permissions().mode() & 0o111 == 0 {
            return None;
        }
    }
    if cfg!(windows)
        && path
            .extension()
            .and_then(OsStr::to_str)
            .is_some_and(|suffix| {
                suffix.eq_ignore_ascii_case("cmd") || suffix.eq_ignore_ascii_case("bat")
            })
    {
        return Some(Err(Error::BatchFile(path)));
    }
    Some(Ok(path))
}

impl CommandSpec {
    pub fn run(
        &self,
        log_root: &Path,
        label: &str,
        cancellation: &Cancellation,
    ) -> Result<CommandOutput, Error> {
        self.run_inner(log_root, label, cancellation, None, None)
    }

    pub fn debug(
        &self,
        log_root: &Path,
        cancellation: &Cancellation,
        debugger: &crate::ide::Debugger,
    ) -> Result<CommandOutput, Error> {
        self.run_inner(log_root, "debug-", cancellation, None, Some(debugger))
    }

    fn run_inner(
        &self,
        log_root: &Path,
        label: &str,
        cancellation: &Cancellation,
        fixed_windows_command: Option<&str>,
        debugger: Option<&crate::ide::Debugger>,
    ) -> Result<CommandOutput, Error> {
        if cancellation.requested() {
            return Err(Error::Cancelled {
                executable: self.executable.clone(),
                logs: log_root.into(),
            });
        }
        let io_error = |logs: &Path, source| Error::Io {
            executable: self.executable.clone(),
            logs: logs.into(),
            source,
        };
        fs::create_dir_all(log_root).map_err(|error| io_error(log_root, error))?;
        let session = tempfile::Builder::new()
            .prefix(label)
            .tempdir_in(log_root)
            .map_err(|error| io_error(log_root, error))?;
        let stdout = session.path().join("stdout.log");
        let stderr = session.path().join("stderr.log");
        let out_file = File::create(&stdout).map_err(|error| io_error(session.path(), error))?;
        let err_file = File::create(&stderr).map_err(|error| io_error(session.path(), error))?;
        let logs = session.keep();
        #[cfg(not(windows))]
        if debugger.is_some() {
            return Err(io_error(
                &logs,
                io::Error::other("native IDE attachment requires Windows"),
            ));
        }

        let mut command = CommandWrap::with_new(&self.executable, |command| {
            command
                .args(&self.args)
                .current_dir(&self.directory)
                .stdin(Stdio::null())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped());
            #[cfg(windows)]
            if let Some(script) = fixed_windows_command {
                use std::os::windows::process::CommandExt;
                command.raw_arg(script);
            }
            #[cfg(not(windows))]
            let _ = fixed_windows_command;
            for (key, value) in &self.environment {
                match value {
                    Some(value) => {
                        command.env(key, value);
                    }
                    None => {
                        command.env_remove(key);
                    }
                }
            }
        });
        #[cfg(windows)]
        {
            if debugger.is_some() {
                command.wrap(process_wrap::std::CreationFlags(
                    windows::Win32::System::Threading::CREATE_SUSPENDED,
                ));
            }
            command.wrap(process_wrap::std::JobObject);
        }
        #[cfg(unix)]
        command.wrap(process_wrap::std::ProcessGroup::leader());

        let start = Instant::now();
        let mut child = command.spawn().map_err(|error| io_error(&logs, error))?;
        let process_id = child.inner().id();
        let streams = (|| {
            let stdout = child
                .stdout()
                .take()
                .ok_or_else(|| io::Error::other("stdout pipe missing"))?;
            let stderr = child
                .stderr()
                .take()
                .ok_or_else(|| io::Error::other("stderr pipe missing"))?;
            Ok::<_, io::Error>((
                copy_output(stdout, out_file)?,
                copy_output(stderr, err_file)?,
            ))
        })();
        let (out, err) = match streams {
            Ok(streams) => streams,
            Err(error) => {
                child.kill().map_err(|kill| io_error(&logs, kill))?;
                return Err(io_error(&logs, error));
            }
        };
        #[cfg(windows)]
        let attached = debugger
            .map(|debugger| debugger.attach(child.as_ref(), &logs, cancellation))
            .transpose()
            .map_err(|error| {
                if cancellation.requested() {
                    Error::Cancelled {
                        executable: self.executable.clone(),
                        logs: logs.as_path().into(),
                    }
                } else {
                    io_error(&logs, error)
                }
            });
        #[cfg(not(windows))]
        let attached = Ok(());
        let outcome = attached.and_then(|_| self.wait(child.as_mut(), start, cancellation, &logs));
        #[cfg(windows)]
        child.kill().map_err(|error| io_error(&logs, error))?;
        #[cfg(not(windows))]
        if outcome.is_err() {
            child.kill().map_err(|error| io_error(&logs, error))?;
        }
        let out_result = finish_output(out);
        let err_result = finish_output(err);
        let status = outcome?;
        out_result
            .and(err_result)
            .map_err(|error| io_error(&logs, error))?;
        Ok(CommandOutput {
            process_id,
            success: status.success(),
            exit_code: status.code(),
            elapsed_ms: start.elapsed().as_millis(),
            stdout,
            stderr,
        })
    }

    fn wait(
        &self,
        child: &mut dyn ChildWrapper,
        start: Instant,
        cancellation: &Cancellation,
        logs: &Path,
    ) -> Result<ExitStatus, Error> {
        loop {
            // Wait for the Windows job leader. Compiler helpers such as mspdbsrv can keep
            // running with inherited output handles after the command has returned.
            #[cfg(windows)]
            let status = child.inner_mut().try_wait();
            #[cfg(not(windows))]
            let status = child.try_wait();
            if let Some(status) = status.map_err(|source| Error::Io {
                executable: self.executable.clone(),
                logs: logs.into(),
                source,
            })? {
                return Ok(status);
            }
            if cancellation.requested() {
                return Err(Error::Cancelled {
                    executable: self.executable.clone(),
                    logs: logs.into(),
                });
            }
            let remaining = self.timeout.saturating_sub(start.elapsed());
            if remaining.is_zero() {
                return Err(Error::TimedOut {
                    executable: self.executable.clone(),
                    timeout: self.timeout,
                    logs: logs.into(),
                });
            }
            thread::sleep(remaining.min(POLL_INTERVAL));
        }
    }
}

pub fn conan_environment(
    directory: &Path,
    cancellation: &Cancellation,
) -> Result<BTreeMap<OsString, Option<OsString>>, Box<dyn std::error::Error>> {
    capture_batch_environment(directory, "call conanbuild.bat >nul && set", cancellation)
}

pub fn capture_batch_environment(
    directory: &Path,
    command: &str,
    cancellation: &Cancellation,
) -> Result<BTreeMap<OsString, Option<OsString>>, Box<dyn std::error::Error>> {
    if !cfg!(windows) {
        return Err("Windows tool activation requires cmd.exe".into());
    }
    let directory = dunce::canonicalize(directory)?;
    let temp = tempfile::tempdir()?;
    let system = std::env::var_os("SystemRoot").ok_or("SystemRoot is missing")?;
    let executable = PathBuf::from(system).join("System32").join("cmd.exe");
    let spec = CommandSpec {
        executable,
        directory: directory.to_owned(),
        args: ["/d", "/u", "/v:off", "/c"]
            .into_iter()
            .map(Into::into)
            .collect(),
        environment: BTreeMap::new(),
        timeout: Duration::from_secs(60),
    };
    let output = spec.run_inner(
        temp.path(),
        "activation-",
        cancellation,
        Some(command),
        None,
    )?;
    if !output.success {
        let detail = fs::read(&output.stderr)?;
        let text = if detail.get(1) == Some(&0) {
            String::from_utf16_lossy(
                &detail
                    .as_chunks::<2>()
                    .0
                    .iter()
                    .copied()
                    .map(u16::from_le_bytes)
                    .collect::<Vec<_>>(),
            )
        } else {
            String::from_utf8_lossy(&detail).into_owned()
        };
        return Err(format!(
            "could not activate the build environment in {} (exit {:?}): {}",
            directory.display(),
            output.exit_code,
            text.trim(),
        )
        .into());
    }
    let bytes = fs::read(output.stdout)?;
    if bytes.len() % 2 != 0 {
        return Err("cmd.exe returned an incomplete UTF-16 environment".into());
    }
    let text = String::from_utf16(
        &bytes
            .as_chunks::<2>()
            .0
            .iter()
            .copied()
            .map(u16::from_le_bytes)
            .collect::<Vec<_>>(),
    )?;
    let before: BTreeMap<OsString, OsString> = std::env::vars_os()
        .filter_map(|(name, value)| {
            name.to_str()
                .map(|name| (name.to_uppercase().into(), value))
        })
        .collect();
    let mut after = BTreeMap::<OsString, OsString>::new();
    for (name, value) in text
        .trim_start_matches('\u{feff}')
        .lines()
        .filter_map(|line| line.split_once('='))
    {
        if !name.is_empty() {
            after.insert(name.to_uppercase().into(), value.into());
        }
    }
    let mut changes = BTreeMap::new();
    for name in before.keys().chain(after.keys()) {
        let value = after.get(name);
        if before.get(name) != value {
            changes.insert(name.clone(), value.cloned());
        }
    }
    Ok(changes)
}

fn copy_output(
    mut pipe: impl Read + Send + 'static,
    mut log: File,
) -> io::Result<JoinHandle<io::Result<()>>> {
    thread::Builder::new()
        .name("almond-child-output".into())
        .spawn(move || {
            io::copy(&mut pipe, &mut log)?;
            Ok(())
        })
}

fn finish_output(thread: JoinHandle<io::Result<()>>) -> io::Result<()> {
    thread
        .join()
        .map_err(|_| io::Error::other("output reader panicked"))?
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    const ROLE: &str = "ALMOND_RUNNER_TEST_ROLE";
    const PROBE: [&str; 3] = ["--exact", "process::tests::probe", "--nocapture"];

    fn fixture(directory: &Path, role: &str, timeout: Duration) -> CommandSpec {
        CommandSpec {
            executable: std::env::current_exe().unwrap(),
            args: PROBE.into_iter().map(OsString::from).collect(),
            directory: directory.to_owned(),
            environment: BTreeMap::from([(ROLE.into(), Some(role.into()))]),
            timeout,
        }
    }

    #[test]
    fn probe() {
        match std::env::var(ROLE).as_deref() {
            Ok("flood") => {
                let noise = vec![b'x'; 1024 * 1024];
                thread::scope(|scope| {
                    scope.spawn(|| io::stderr().write_all(&noise).unwrap());
                    io::stdout().write_all(&noise).unwrap();
                });
                std::process::exit(37);
            }
            Ok("parent") => {
                let mut grandchild = std::process::Command::new(std::env::current_exe().unwrap())
                    .args(PROBE)
                    .env(ROLE, "grandchild")
                    .spawn()
                    .unwrap();
                grandchild.wait().unwrap();
            }
            #[cfg(windows)]
            Ok("exiting-parent") => {
                let mut grandchild = std::process::Command::new(std::env::current_exe().unwrap())
                    .args(PROBE)
                    .env(ROLE, "grandchild")
                    .spawn()
                    .unwrap();
                let deadline = Instant::now() + Duration::from_secs(5);
                while !Path::new("heartbeat").exists() {
                    if grandchild.try_wait().unwrap().is_some() || Instant::now() >= deadline {
                        panic!("background child did not start");
                    }
                    thread::sleep(Duration::from_millis(20));
                }
                std::process::exit(37);
            }
            Ok("grandchild") => {
                fs::write("ready", b"started").unwrap();
                loop {
                    fs::OpenOptions::new()
                        .create(true)
                        .append(true)
                        .open("heartbeat")
                        .unwrap()
                        .write_all(b".")
                        .unwrap();
                    thread::sleep(Duration::from_millis(30));
                }
            }
            Ok("sleep") => thread::sleep(Duration::from_secs(30)),
            _ => {}
        }
    }

    #[test]
    fn reuses_the_console_handler_across_nested_operations() {
        let first = Cancellation::from_console().unwrap();
        let second = Cancellation::from_console().unwrap();
        assert!(Arc::ptr_eq(&first.0, &second.0));
    }

    #[test]
    fn drains_both_pipes_and_preserves_a_child_exit_code() {
        let directory = tempfile::tempdir().unwrap();
        let spec = fixture(directory.path(), "flood", Duration::from_secs(10));
        let output = spec
            .run(directory.path(), "flood-", &Cancellation::default())
            .unwrap();
        assert_eq!(output.exit_code, Some(37));
        assert!(fs::metadata(&output.stdout).unwrap().len() >= 1024 * 1024);
        assert!(fs::metadata(&output.stderr).unwrap().len() >= 1024 * 1024);
        assert!(matches!(
            output.require_success(&spec.executable),
            Err(Error::Failed {
                exit_code: Some(37),
                ..
            })
        ));
    }

    #[test]
    fn cancels_the_descendant_after_a_handshake() {
        let directory = tempfile::tempdir().unwrap();
        let cancellation = Cancellation::default();
        let spec = fixture(directory.path(), "parent", Duration::from_secs(10));
        let outcome = thread::scope(|scope| {
            let worker = scope.spawn(|| spec.run(directory.path(), "cancel-", &cancellation));
            let start = Instant::now();
            while !directory.path().join("heartbeat").exists()
                && start.elapsed() < Duration::from_secs(5)
            {
                thread::sleep(Duration::from_millis(20));
            }
            assert!(directory.path().join("ready").is_file());
            cancellation.cancel();
            worker.join().unwrap()
        });
        assert!(
            matches!(outcome, Err(Error::Cancelled { .. })),
            "{outcome:?}"
        );
        let path = directory.path().join("heartbeat");
        let size = fs::metadata(&path).unwrap().len();
        thread::sleep(Duration::from_millis(150));
        assert_eq!(fs::metadata(path).unwrap().len(), size);
    }

    #[cfg(windows)]
    #[test]
    fn stops_the_windows_job_when_its_leader_fails() {
        let directory = tempfile::tempdir().unwrap();
        let spec = fixture(directory.path(), "exiting-parent", Duration::from_secs(5));
        let output = spec
            .run(directory.path(), "background-", &Cancellation::default())
            .unwrap();
        assert!(matches!(
            output.require_success(&spec.executable),
            Err(Error::Failed {
                exit_code: Some(37),
                ..
            })
        ));
        let heartbeat = directory.path().join("heartbeat");
        let size = fs::metadata(&heartbeat).unwrap().len();
        thread::sleep(Duration::from_millis(150));
        assert_eq!(fs::metadata(heartbeat).unwrap().len(), size);
    }

    #[test]
    fn times_out_without_waiting_for_the_applications_sleep() {
        let directory = tempfile::tempdir().unwrap();
        let timeout = Duration::from_millis(200);
        let spec = fixture(directory.path(), "sleep", timeout);
        let start = Instant::now();
        let outcome = spec.run(directory.path(), "timeout-", &Cancellation::default());
        assert!(
            matches!(outcome, Err(Error::TimedOut { timeout: actual, .. }) if actual == timeout),
            "{outcome:?}"
        );
        assert!(start.elapsed() < Duration::from_secs(5));
    }
}
