use super::Result;
use clap::Subcommand;
use serde_json::{Value, json};
use std::ffi::OsString;
use std::io;
use std::mem::ManuallyDrop;
use std::os::windows::ffi::OsStringExt;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::{Duration, Instant};
use windows::Win32::Foundation::{S_OK, VARIANT_BOOL};
use windows::Win32::System::Com::{
    COINIT_APARTMENTTHREADED, CoInitializeEx, CoTaskMemFree, CoUninitialize, CreateBindCtx,
    DISPATCH_FLAGS, DISPATCH_METHOD, DISPATCH_PROPERTYGET, DISPPARAMS, GetRunningObjectTable,
    IDispatch, IMoniker,
};
use windows::Win32::System::Variant::{
    VARIANT, VARIANT_0, VARIANT_0_0, VARIANT_0_0_0, VT_BOOL, VT_BSTR, VT_DISPATCH, VT_I4,
    VariantClear, VariantToInt32,
};
use windows::core::{GUID, Interface, PCWSTR};

#[derive(Subcommand)]
pub enum Command {
    Attach {
        #[arg(long)]
        solution: PathBuf,
        #[arg(long)]
        executable: PathBuf,
        #[arg(long)]
        pid: u32,
    },
    Inspect {
        #[arg(long)]
        solution: PathBuf,
        #[arg(long)]
        resume: bool,
    },
}

pub fn execute(command: Command) -> Result<Value> {
    // Automation calls and all associated COM objects stay on this apartment's thread.
    unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED).ok()? };
    let _apartment = Apartment;
    match command {
        Command::Attach {
            solution,
            executable,
            pid,
        } => {
            let solution = dunce::canonicalize(solution)?;
            let mut opened = false;
            let started = Instant::now();
            while started.elapsed() < Duration::from_secs(75) {
                if let Some(studio) = studio_for(&solution)? {
                    if let Ok(processes) = studio
                        .get("Debugger")
                        .and_then(|debugger| debugger.get("LocalProcesses"))
                    {
                        let count = processes
                            .value("Count", DISPATCH_PROPERTYGET, None)?
                            .number()?;
                        for item in 1..=count {
                            let process = processes
                                .value(
                                    "Item",
                                    DISPATCH_PROPERTYGET | DISPATCH_METHOD,
                                    Some(number(item)),
                                )?
                                .object()?;
                            if process
                                .value("ProcessID", DISPATCH_PROPERTYGET, None)?
                                .number()?
                                == i32::try_from(pid)?
                            {
                                process.value("Attach", DISPATCH_METHOD, None)?;
                                return Ok(json!({"attached": pid, "solution": solution}));
                            }
                        }
                    }
                } else if !opened {
                    crate::process::editor_command(&executable)
                        .arg(&solution)
                        .stdin(Stdio::null())
                        .stdout(Stdio::null())
                        .stderr(Stdio::null())
                        .spawn()?;
                    opened = true;
                }
                std::thread::sleep(Duration::from_millis(250));
            }
            Err(format!(
                "Visual Studio did not find local process {pid} in {}",
                solution.display()
            )
            .into())
        }
        Command::Inspect { solution, resume } => {
            let solution = dunce::canonicalize(solution)?;
            let studio = studio_for(&solution)?
                .ok_or("the requested solution is not open in Visual Studio")?;
            let debugger = studio.get("Debugger")?;
            let mode = debugger
                .value("CurrentMode", DISPATCH_PROPERTYGET, None)?
                .number()?;
            let function = (mode == 2)
                .then(|| {
                    debugger
                        .get("CurrentStackFrame")
                        .and_then(|frame| frame.value("FunctionName", DISPATCH_PROPERTYGET, None))
                        .and_then(|name| name.string())
                })
                .transpose()
                .ok()
                .flatten();
            let source = (mode == 2)
                .then(|| {
                    studio
                        .get("ActiveDocument")
                        .and_then(|document| document.value("FullName", DISPATCH_PROPERTYGET, None))
                        .and_then(|name| name.string())
                })
                .transpose()
                .ok()
                .flatten();
            if resume {
                if mode != 2 {
                    return Err("the requested solution is not paused at a breakpoint".into());
                }
                debugger.value("Go", DISPATCH_METHOD, Some(flag(false)))?;
            }
            Ok(
                json!({"break": mode == 2, "function": function, "source": source, "solution": solution, "resumed": resume}),
            )
        }
    }
}

struct Apartment;

impl Drop for Apartment {
    fn drop(&mut self) {
        // Balances the successfully initialized apartment after its interfaces are released.
        unsafe { CoUninitialize() }
    }
}

fn studio_for(solution: &Path) -> Result<Option<Automation>> {
    // Each call returns an owned COM interface on the initialized apartment.
    let table = unsafe { GetRunningObjectTable(0)? };
    let context = unsafe { CreateBindCtx(0)? };
    let items = unsafe { table.EnumRunning()? };
    let mut matching = None;
    let mut slot = [None];
    // A single output slot matches celt=1, so a fetched-count pointer is optional.
    while unsafe { items.Next(&mut slot, None) } == S_OK {
        let Some(moniker) = slot[0].take() else {
            continue;
        };
        // This display name is allocated by COM and freed after decoding.
        let Ok(raw) = (unsafe { moniker.GetDisplayName(&context, None::<&IMoniker>) }) else {
            continue;
        };
        let display = unsafe { raw.to_string() };
        unsafe { CoTaskMemFree(Some(raw.0.cast())) };
        if !display.is_ok_and(|name| name.starts_with("!VisualStudio.DTE.")) {
            continue;
        }
        let Ok(studio) = (unsafe { table.GetObject(&moniker) })
            .and_then(|object| object.cast::<IDispatch>())
            .map(Automation)
        else {
            continue;
        };
        let path = studio
            .get("Solution")
            .and_then(|solution| solution.value("FullName", DISPATCH_PROPERTYGET, None))
            .and_then(|name| name.wide_path());
        if path.is_ok_and(|path| dunce::canonicalize(path).is_ok_and(|path| path == solution))
            && matching.replace(studio).is_some()
        {
            return Err(format!(
                "the solution is open in multiple Visual Studio instances: {}",
                solution.display()
            )
            .into());
        }
    }
    Ok(matching)
}

struct Automation(IDispatch);

impl Automation {
    fn get(&self, name: &str) -> windows::core::Result<Self> {
        self.value(name, DISPATCH_PROPERTYGET, None)?.object()
    }

    fn value(
        &self,
        name: &str,
        flags: DISPATCH_FLAGS,
        mut argument: Option<VARIANT>,
    ) -> windows::core::Result<Variant> {
        let wide: Vec<_> = name.encode_utf16().chain([0]).collect();
        let name = PCWSTR(wide.as_ptr());
        let iid = GUID::zeroed();
        let mut id = 0;
        let params = DISPPARAMS {
            rgvarg: argument.as_mut().map_or(std::ptr::null_mut(), |arg| arg),
            cArgs: u32::from(argument.is_some()),
            ..Default::default()
        };
        let mut value = Variant(VARIANT::default());
        // This invocation passes either zero arguments or one initialized VARIANT,
        // with a result owned by Variant. IID_NULL requests ordinary dispatch.
        unsafe {
            self.0.GetIDsOfNames(&iid, &name, 1, 0, &mut id)?;
            self.0
                .Invoke(id, &iid, 0, flags, &params, Some(&mut value.0), None, None)?;
        }
        Ok(value)
    }
}

struct Variant(VARIANT);

impl Variant {
    fn number(&self) -> windows::core::Result<i32> {
        // The helper performs Automation type conversion on an initialized VARIANT.
        unsafe { VariantToInt32(&self.0) }
    }

    fn object(&self) -> windows::core::Result<Automation> {
        // VT_DISPATCH selects the interface field. Clone the interface before dropping the variant.
        unsafe {
            let data = &*self.0.Anonymous.Anonymous;
            if data.vt == VT_DISPATCH
                && let Some(dispatch) = data.Anonymous.pdispVal.as_ref()
            {
                return Ok(Automation(dispatch.clone()));
            }
        }
        Err(io::Error::other("Visual Studio did not return a dispatch object").into())
    }

    fn wide_path(&self) -> windows::core::Result<PathBuf> {
        self.as_wide()
            .map(|value| PathBuf::from(OsString::from_wide(value)))
    }

    fn string(&self) -> windows::core::Result<String> {
        self.as_wide().map(String::from_utf16_lossy)
    }

    fn as_wide(&self) -> windows::core::Result<&[u16]> {
        // VT_BSTR selects the string field, whose borrow ends before VariantClear.
        unsafe {
            let data = &*self.0.Anonymous.Anonymous;
            if data.vt == VT_BSTR {
                return Ok(&data.Anonymous.bstrVal);
            }
        }
        Err(io::Error::other("Visual Studio did not return a string").into())
    }
}

impl Drop for Variant {
    fn drop(&mut self) {
        // The owned result is cleared exactly once, including error paths.
        let _ = unsafe { VariantClear(&mut self.0) };
    }
}

fn number(input: i32) -> VARIANT {
    VARIANT {
        Anonymous: VARIANT_0 {
            Anonymous: ManuallyDrop::new(VARIANT_0_0 {
                vt: VT_I4,
                Anonymous: VARIANT_0_0_0 { lVal: input },
                ..Default::default()
            }),
        },
    }
}

fn flag(input: bool) -> VARIANT {
    VARIANT {
        Anonymous: VARIANT_0 {
            Anonymous: ManuallyDrop::new(VARIANT_0_0 {
                vt: VT_BOOL,
                Anonymous: VARIANT_0_0_0 {
                    boolVal: VARIANT_BOOL::from(input),
                },
                ..Default::default()
            }),
        },
    }
}
