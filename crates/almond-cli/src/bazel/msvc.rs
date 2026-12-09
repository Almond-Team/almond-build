use clap::Args;
use std::ffi::OsString;
use std::io::{self, Write};
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use windows_sys::Win32::Globalization::{CP_ACP, MultiByteToWideChar};
use windows_sys::Win32::System::Threading::DETACHED_PROCESS;

#[derive(Args)]
pub struct Options {
    compiler: PathBuf,
    #[arg(last = true, value_name = "ARG")]
    arguments: Vec<OsString>,
}

pub fn execute(options: Options) -> io::Result<i32> {
    let result = Command::new(&options.compiler)
        .args(options.arguments)
        .creation_flags(DETACHED_PROCESS)
        .stdin(Stdio::null())
        .output()?;
    let mut stdout = io::stdout().lock();
    stdout.write_all(decode(&result.stdout)?.as_bytes())?;
    io::stderr()
        .lock()
        .write_all(decode(&result.stderr)?.as_bytes())?;
    if result.status.success()
        && let Some(map) = std::env::var_os("ALMOND_BAZEL_MODMAP")
    {
        let contents = std::fs::read_to_string(map)?;
        let mut paths = contents
            .lines()
            .filter_map(|line| {
                line.strip_prefix("/reference ")
                    .and_then(|value| value.split_once('='))
                    .map(|(_, file)| file.trim().trim_matches('"'))
                    .filter(|file| !file.is_empty())
            })
            .peekable();
        if paths.peek().is_some() && !result.stdout.is_empty() && !result.stdout.ends_with(b"\n") {
            writeln!(stdout)?;
        }
        for path in paths {
            writeln!(stdout, "Note: including file: {path}")?;
        }
    }
    stdout.flush()?;
    Ok(result.status.code().unwrap_or(1))
}

fn decode(bytes: &[u8]) -> io::Result<String> {
    if bytes.is_empty() {
        return Ok(String::new());
    }
    let length = i32::try_from(bytes.len()).map_err(io::Error::other)?;
    // The first call measures the output for this valid input buffer.
    let length_wide =
        unsafe { MultiByteToWideChar(CP_ACP, 0, bytes.as_ptr(), length, std::ptr::null_mut(), 0) };
    if length_wide <= 0 {
        return Err(io::Error::last_os_error());
    }
    let mut wide = vec![0; length_wide as usize];
    // The allocated buffer has exactly the size reported by the measurement above.
    let written = unsafe {
        MultiByteToWideChar(
            CP_ACP,
            0,
            bytes.as_ptr(),
            length,
            wide.as_mut_ptr(),
            length_wide,
        )
    };
    if written <= 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(String::from_utf16_lossy(&wide[..written as usize]))
}
