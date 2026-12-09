use crate::model::{Compiler, Profile};
use crate::process::{self, Cancellation, CommandSpec};
use crate::settings::{Settings, Tool};
use serde::Deserialize;
use std::collections::BTreeMap;
use std::ffi::{OsStr, OsString};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

#[derive(Deserialize)]
pub struct WindowsTools {
    pub msvc_toolset: String,
    pub sdk_version: String,
    pub clang_version: String,
}

pub fn windows() -> Result<WindowsTools, serde_json::Error> {
    serde_json::from_str(include_str!("../../../resources/config/windows-tools.json"))
}

pub fn llvm_tool(root: &Path, settings: &Settings, name: &str) -> Result<PathBuf, process::Error> {
    let colocated = settings
        .tool(Tool::ClangCl, root)
        .and_then(|item| process::find_executable(item.value.as_os_str(), root).ok())
        .map(|path| {
            path.with_file_name(if cfg!(windows) {
                format!("{name}.exe")
            } else {
                name.into()
            })
        })
        .filter(|path| path.is_file());
    colocated.map_or_else(|| process::find_executable(OsStr::new(name), root), Ok)
}

pub struct Clang {
    pub driver: PathBuf,
    pub linker: PathBuf,
    pub archive: PathBuf,
    pub version: String,
}

impl Clang {
    pub fn add_to_path(
        &self,
        environment: &mut BTreeMap<OsString, Option<OsString>>,
    ) -> Result<(), Box<dyn std::error::Error>> {
        let previous = environment
            .get(OsStr::new("PATH"))
            .cloned()
            .unwrap_or_else(|| std::env::var_os("PATH"))
            .unwrap_or_default();
        let directory = self.driver.parent().ok_or("clang-cl has no directory")?;
        let path = std::env::join_paths(
            std::iter::once(directory.to_owned()).chain(std::env::split_paths(&previous)),
        )?;
        environment.insert("PATH".into(), Some(path));
        Ok(())
    }
}

pub struct VisualStudio {
    pub installation: PathBuf,
    pub driver: PathBuf,
}

pub struct ActiveWindows {
    pub sdk: String,
    pub msvc: VisualStudio,
    pub clang: Option<Clang>,
    pub environment: BTreeMap<OsString, Option<OsString>>,
}

pub fn activate(
    root: &Path,
    settings: &Settings,
    profile: &Profile,
    cancellation: &Cancellation,
) -> Result<ActiveWindows, Box<dyn std::error::Error>> {
    profile.windows_x64()?;
    let pins = windows()?;
    let msvc = visual_studio(root, settings, cancellation)?;
    let batch = msvc.installation.join("VC/Auxiliary/Build");
    let command = format!(
        "call vcvarsall.bat x64 {} -vcvars_ver={} >nul && set",
        pins.sdk_version, pins.msvc_toolset
    );
    let mut environment = process::capture_batch_environment(&batch, &command, cancellation)?;
    let get = |name| {
        environment
            .get(OsStr::new(name))
            .cloned()
            .unwrap_or_else(|| std::env::var_os(name))
    };
    let sdk = get("WINDOWSSDKVERSION").ok_or("vcvarsall did not select a Windows SDK")?;
    let toolkit = get("VCTOOLSVERSION").ok_or("vcvarsall did not select an MSVC toolset")?;
    if sdk.to_string_lossy().trim_end_matches(['\\', '/']) != pins.sdk_version
        || toolkit != pins.msvc_toolset.as_str()
    {
        return Err("vcvarsall selected a different Windows SDK or MSVC toolset".into());
    }
    let clang = matches!(profile.compiler, Compiler::ClangCl)
        .then(|| clang(root, settings, cancellation))
        .transpose()?;
    if let Some(llvm) = &clang {
        llvm.add_to_path(&mut environment)?;
    }
    Ok(ActiveWindows {
        sdk: pins.sdk_version,
        msvc,
        clang,
        environment,
    })
}

pub fn visual_studio(
    root: &Path,
    settings: &Settings,
    cancellation: &Cancellation,
) -> Result<VisualStudio, Box<dyn std::error::Error>> {
    let pins = windows()?;
    let installation = if let Some(path) = settings.tool(Tool::VisualStudio, root) {
        dunce::canonicalize(path.value)?
    } else {
        let program_files =
            std::env::var_os("ProgramFiles(x86)").ok_or("ProgramFiles(x86) was not set")?;
        let vswhere =
            PathBuf::from(program_files).join("Microsoft Visual Studio/Installer/vswhere.exe");
        let spec = CommandSpec {
            executable: vswhere,
            directory: root.to_owned(),
            timeout: Duration::from_secs(30),
            environment: BTreeMap::new(),
            args: [
                "-latest",
                "-products",
                "*",
                "-requires",
                "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                "-property",
                "installationPath",
            ]
            .into_iter()
            .map(Into::into)
            .collect(),
        };
        let report = spec
            .run(&root.join("build/almond/logs"), "vswhere-", cancellation)?
            .require_success(&spec.executable)?;
        let path = fs::read_to_string(report.stdout)?;
        if path.trim().is_empty() {
            return Err("vswhere did not find an installation with the MSVC C++ tools".into());
        }
        dunce::canonicalize(path.trim())?
    };
    let host = installation
        .join("VC/Tools/MSVC")
        .join(pins.msvc_toolset)
        .join("bin/Hostx64/x64");
    let driver = host.join("cl.exe");
    let linker = host.join("link.exe");
    if !driver.is_file()
        || !linker.is_file()
        || !installation
            .join("VC/Auxiliary/Build/vcvarsall.bat")
            .is_file()
    {
        return Err(format!(
            "the pinned MSVC tools are incomplete under {}",
            installation.display()
        )
        .into());
    }
    Ok(VisualStudio {
        installation,
        driver,
    })
}

pub fn clang(
    root: &Path,
    settings: &Settings,
    cancellation: &Cancellation,
) -> Result<Clang, Box<dyn std::error::Error>> {
    let pins = windows()?;
    let name = settings
        .tool(Tool::ClangCl, root)
        .expect("clang-cl default")
        .value;
    let driver = process::find_executable(name.as_os_str(), root)?;
    let sibling = |file: &str| -> Result<PathBuf, process::Error> {
        let candidate = driver.with_file_name(file);
        if candidate.is_file() {
            Ok(candidate)
        } else {
            process::find_executable(OsStr::new(file), root)
        }
    };
    let linker = sibling("lld-link.exe")?;
    let archive = sibling("llvm-lib.exe")?;
    let spec = CommandSpec {
        executable: driver.clone(),
        directory: root.to_owned(),
        args: vec!["--version".into()],
        environment: BTreeMap::new(),
        timeout: Duration::from_secs(30),
    };
    let report = spec
        .run(
            &root.join("build/almond/logs"),
            "clang-cl-version-",
            cancellation,
        )?
        .require_success(&driver)?;
    let banner = fs::read_to_string(report.stdout)?;
    let version = banner
        .lines()
        .find_map(|line| {
            line.strip_prefix("clang version ")?
                .split_whitespace()
                .next()
        })
        .ok_or("clang-cl did not report its version")?;
    let target = banner
        .lines()
        .find_map(|line| line.strip_prefix("Target: "))
        .ok_or("clang-cl did not report its target")?;
    if version != pins.clang_version
        || !target.starts_with("x86_64-")
        || !target.contains("-windows-msvc")
    {
        return Err(format!(
            "expected clang-cl {} for Windows x64 MSVC, found {version} for {target}",
            pins.clang_version
        )
        .into());
    }
    Ok(Clang {
        driver,
        linker,
        archive,
        version: version.to_owned(),
    })
}
