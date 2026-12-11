use super::{Change, Result};
use std::io;
use std::os::windows::ffi::OsStrExt;
use std::path::Path;
use std::time::Duration;
use windows_sys::Win32::Foundation::{HANDLE, INVALID_HANDLE_VALUE, WAIT_OBJECT_0, WAIT_TIMEOUT};
use windows_sys::Win32::Storage::FileSystem::{
    FILE_NOTIFY_CHANGE_DIR_NAME, FILE_NOTIFY_CHANGE_FILE_NAME, FILE_NOTIFY_CHANGE_LAST_WRITE,
    FILE_NOTIFY_CHANGE_SIZE, FindCloseChangeNotification, FindFirstChangeNotificationW,
    FindNextChangeNotification,
};
use windows_sys::Win32::System::Threading::WaitForSingleObject;

pub(super) struct Watch(HANDLE);

impl Watch {
    pub fn new(root: &Path) -> Result<Self> {
        let mut name: Vec<_> = root.as_os_str().encode_wide().collect();
        if name.contains(&0) {
            return Err("workspace path contains NUL".into());
        }
        name.push(0);
        let flags = FILE_NOTIFY_CHANGE_FILE_NAME
            | FILE_NOTIFY_CHANGE_DIR_NAME
            | FILE_NOTIFY_CHANGE_LAST_WRITE
            | FILE_NOTIFY_CHANGE_SIZE;
        // The name is absolute and NUL-terminated. Win32 reads it during registration.
        let handle = unsafe { FindFirstChangeNotificationW(name.as_ptr(), 1, flags) };
        if handle == INVALID_HANDLE_VALUE {
            return Err(io::Error::last_os_error().into());
        }
        Ok(Self(handle))
    }

    pub fn wait(&self, timeout: Duration) -> Result<Option<Change>> {
        let milliseconds = u32::try_from(timeout.as_millis())?.max(1);
        // This wait uses the live, owned change notification handle.
        match unsafe { WaitForSingleObject(self.0, milliseconds) } {
            WAIT_TIMEOUT => Ok(None),
            WAIT_OBJECT_0 => {
                // Rearm only after the previous notification was signalled. The OS remembers
                // changes between receipts. Each signal leads to a snapshot of the workspace.
                if unsafe { FindNextChangeNotification(self.0) } == 0 {
                    return Err(io::Error::last_os_error().into());
                }
                Ok(Some(Change {
                    relevant: true,
                    rescan: true,
                }))
            }
            _ => Err(io::Error::last_os_error().into()),
        }
    }
}

impl Drop for Watch {
    fn drop(&mut self) {
        // This is the unique owner and closing ends the registration.
        unsafe { FindCloseChangeNotification(self.0) };
    }
}
