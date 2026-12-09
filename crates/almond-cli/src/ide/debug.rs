use super::{Debugger, Editor};
use crate::process::Cancellation;
use process_wrap::std::ChildWrapper;
use std::fs::File;
use std::io;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::path::Path;
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};
use windows_sys::Win32::Foundation::INVALID_HANDLE_VALUE;
use windows_sys::Win32::System::Diagnostics::Debug::CheckRemoteDebuggerPresent;
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, TH32CS_SNAPTHREAD, THREADENTRY32, Thread32First, Thread32Next,
};
use windows_sys::Win32::System::Threading::{OpenThread, ResumeThread, THREAD_SUSPEND_RESUME};

impl Debugger {
    pub fn attach(
        &self,
        process: &dyn ChildWrapper,
        logs: &Path,
        cancellation: &Cancellation,
    ) -> io::Result<()> {
        let process_handle = process
            .process_handle()
            .ok_or_else(|| io::Error::other("debug process has no Windows handle"))?;
        let primary = original_thread(process.id())?;
        let mut adapter = self.start_adapter(process.id(), logs)?;
        let outcome = (|| {
            let started = Instant::now();
            loop {
                if cancellation.requested() {
                    return Err(io::Error::new(
                        io::ErrorKind::Interrupted,
                        "native debugger attachment cancelled",
                    ));
                }
                let mut attached = 0;
                // This handle belongs to the suspended workload just launched by Almond.
                if unsafe {
                    CheckRemoteDebuggerPresent(process_handle.as_raw_handle(), &mut attached)
                } == 0
                {
                    return Err(io::Error::last_os_error());
                }
                if attached != 0 {
                    // This is the original suspended thread, saved before the adapter starts.
                    if unsafe { ResumeThread(primary.as_raw_handle()) } == u32::MAX {
                        return Err(io::Error::last_os_error());
                    }
                    return Ok(());
                }
                if let Some(status) = adapter.try_wait()?
                    && !status.success()
                {
                    return Err(io::Error::other(format!(
                        "IDE attach returned {status}; see debugger.log"
                    )));
                }
                if started.elapsed() >= Duration::from_secs(90) {
                    return Err(io::Error::new(
                        io::ErrorKind::TimedOut,
                        "IDE did not attach in 90 seconds; see debugger.log",
                    ));
                }
                thread::sleep(Duration::from_millis(100));
            }
        })();
        if outcome.is_err()
            && matches!(self.editor, Editor::VisualStudio)
            && adapter.try_wait()?.is_none()
        {
            let _ = adapter.kill();
            let _ = adapter.wait();
        }
        outcome
    }

    fn start_adapter(&self, pid: u32, logs: &Path) -> io::Result<std::process::Child> {
        let id = pid.to_string();
        let mut adapter = match self.editor {
            Editor::Rider => {
                let mut command = crate::process::editor_command(&self.program);
                command
                    .args(["attach-to-process", "native", &id])
                    .arg(&self.solution);
                command
            }
            Editor::VisualStudio => {
                let mut command = Command::new(std::env::current_exe()?);
                command
                    .args([
                        "visual-studio-adapter",
                        "attach",
                        "--pid",
                        &id,
                        "--executable",
                    ])
                    .arg(&self.program)
                    .arg("--solution")
                    .arg(&self.solution);
                command
            }
        };
        let transcript = File::create(logs.join("debugger.log"))?;
        adapter
            .current_dir(
                self.solution
                    .parent()
                    .ok_or_else(|| io::Error::other("solution has no directory"))?,
            )
            .stdin(Stdio::null())
            .stdout(transcript.try_clone()?)
            .stderr(transcript)
            .spawn()
    }
}

fn original_thread(pid: u32) -> io::Result<OwnedHandle> {
    // The global thread snapshot is queried only by the PID returned for our child.
    let snapshot = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0) };
    if snapshot == INVALID_HANDLE_VALUE {
        return Err(io::Error::last_os_error());
    }
    // The successful call returns a snapshot handle that must be closed once.
    let snapshot = unsafe { OwnedHandle::from_raw_handle(snapshot) };
    let mut row = THREADENTRY32 {
        dwSize: std::mem::size_of::<THREADENTRY32>() as u32,
        ..Default::default()
    };
    // The struct has the size required by Thread32First/Thread32Next.
    if unsafe { Thread32First(snapshot.as_raw_handle(), &mut row) } == 0 {
        return Err(io::Error::last_os_error());
    }
    let mut primary = None;
    loop {
        if row.th32OwnerProcessID == pid && primary.replace(row.th32ThreadID).is_some() {
            return Err(io::Error::other(
                "newly suspended program already has multiple threads",
            ));
        }
        // Continue reading from the same live snapshot into the initialized buffer.
        if unsafe { Thread32Next(snapshot.as_raw_handle(), &mut row) } == 0 {
            break;
        }
    }
    let id =
        primary.ok_or_else(|| io::Error::other("cannot identify the suspended program thread"))?;
    // Open only the original thread with the right needed for ResumeThread.
    let thread = unsafe { OpenThread(THREAD_SUSPEND_RESUME, 0, id) };
    if thread.is_null() {
        return Err(io::Error::last_os_error());
    }
    // The successful API returned a unique owned thread handle.
    Ok(unsafe { OwnedHandle::from_raw_handle(thread) })
}
