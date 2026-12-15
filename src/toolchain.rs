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
    serde_json::from_str(include_str!("../resources/config/windows-tools.json"))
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
    pub version: Option<String>,
    toolset_directory: PathBuf,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct VsInstance {
    installation_path: PathBuf,
    installation_version: String,
    is_complete: bool,
    #[serde(default)]
    is_reboot_required: bool,
}

impl VisualStudio {
    pub fn msbuild(&self) -> Option<PathBuf> {
        let directory = self.installation.join("MSBuild");
        let executable = |layout: &Path| {
            let bin = layout.join("Bin");
            [
                bin.join("amd64").join("MSBuild.exe"),
                bin.join("MSBuild.exe"),
            ]
            .into_iter()
            .find(|path| path.is_file())
        };
        executable(&directory.join("Current")).or_else(|| {
            fs::read_dir(&directory)
                .ok()?
                .filter_map(|entry| {
                    let entry = entry.ok()?;
                    let version = version_parts(entry.file_name().to_str()?)?;
                    Some((version, executable(&entry.path())?))
                })
                .max()
                .map(|(_, path)| path)
        })
    }

    pub fn require_msbuild(&self) -> Result<PathBuf, Box<dyn std::error::Error>> {
        self.msbuild().ok_or_else(|| {
            format!("MSBuild.exe was not found under {}. Check the MSBuild component in Visual Studio Installer.",
                self.installation.display()).into()
        })
    }

    pub fn fingerprint(&self, msbuild: Option<&Path>) -> Result<String, std::io::Error> {
        let mut hash = blake3::Hasher::new();
        let mut add = |bytes: &[u8]| {
            hash.update(&(bytes.len() as u64).to_le_bytes());
            hash.update(bytes);
        };
        add(self.installation.as_os_str().as_encoded_bytes());
        add(self.version.as_deref().unwrap_or_default().as_bytes());
        let linker = self.driver.with_file_name("link.exe");
        let vcvars = self.installation.join("VC/Auxiliary/Build/vcvarsall.bat");
        for path in [self.driver.as_path(), &linker, &vcvars]
            .into_iter()
            .chain(msbuild)
        {
            let metadata = fs::metadata(path)?;
            let path: PathBuf = path.components().collect();
            add(path.as_os_str().as_encoded_bytes());
            add(&metadata.len().to_le_bytes());
            if let Ok(modified) = metadata.modified()
                && let Ok(age) = modified.duration_since(std::time::UNIX_EPOCH)
            {
                add(&age.as_nanos().to_le_bytes());
            }
        }
        Ok(hash.finalize().to_hex().to_string())
    }

    pub fn xmake_environment(&self, environment: &mut BTreeMap<OsString, Option<OsString>>) {
        let version = self
            .version
            .as_deref()
            .and_then(version_parts)
            .map(|parts| format!("{}.0", parts[0]))
            .or_else(|| {
                // Explicit roots work without a registered Visual Studio instance.
                let script = self.installation.join("Common7/Tools/VsDevCmd.bat");
                fs::read_to_string(script).ok()?.lines().find_map(|line| {
                    let (command, value) = line.trim().trim_end_matches('"').split_once('=')?;
                    (command.eq_ignore_ascii_case("set \"VisualStudioVersion")
                        || command.eq_ignore_ascii_case("set VisualStudioVersion"))
                    .then(|| value.to_owned())
                })
            });
        // The Visual Studio batch files append relative paths to these variables.
        environment.extend([
            (
                "VCINSTALLDIR".into(),
                Some(self.installation.join("VC").join("").into_os_string()),
            ),
            (
                "VSINSTALLDIR".into(),
                Some(self.installation.join("").into_os_string()),
            ),
            // clang-cl otherwise treats VCINSTALLDIR as a legacy VC layout.
            (
                "VCTOOLSINSTALLDIR".into(),
                Some(self.toolset_directory.join("").into_os_string()),
            ),
            ("VISUALSTUDIOVERSION".into(), version.map(Into::into)),
        ]);
    }
}

fn version_parts(value: &str) -> Option<Vec<u32>> {
    value.split('.').map(|part| part.parse().ok()).collect()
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
    if let Some(path) = settings.tool(Tool::VisualStudio, root) {
        let installation = dunce::canonicalize(path.value)?;
        return validate_visual_studio(installation, None, &pins);
    }
    let program_files =
        std::env::var_os("ProgramFiles(x86)").ok_or("ProgramFiles(x86) was not set")?;
    let spec = CommandSpec {
        executable: PathBuf::from(program_files)
            .join("Microsoft Visual Studio/Installer/vswhere.exe"),
        directory: root.to_owned(),
        timeout: Duration::from_secs(30),
        environment: BTreeMap::new(),
        args: [
            "-all",
            "-products",
            "*",
            "-requires",
            "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
            "-format",
            "json",
            "-utf8",
        ]
        .into_iter()
        .map(Into::into)
        .collect(),
    };
    let report = spec
        .run(&root.join("build/almond/logs"), "vswhere-", cancellation)?
        .require_success(&spec.executable)?;
    let bytes = fs::read(report.stdout)?;
    let instances = serde_json::from_slice(bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&bytes))?;
    select_visual_studio(instances, &pins)
}

fn select_visual_studio(
    instances: Vec<VsInstance>,
    pins: &WindowsTools,
) -> Result<VisualStudio, Box<dyn std::error::Error>> {
    let mut eligible = Vec::new();
    let mut skipped = Vec::new();
    for instance in instances {
        if instance.is_reboot_required || !instance.is_complete {
            let status = if instance.is_reboot_required {
                "restart required"
            } else {
                "installation incomplete"
            };
            skipped.push(format!(
                "{} ({status})",
                instance.installation_path.display()
            ));
        } else {
            eligible.push(instance);
        }
    }
    eligible.sort_by_cached_key(|instance| {
        std::cmp::Reverse(version_parts(&instance.installation_version))
    });
    for instance in eligible {
        let result = dunce::canonicalize(&instance.installation_path)
            .map_err(Into::into)
            .and_then(|path| {
                validate_visual_studio(path, Some(instance.installation_version), pins)
            });
        match result {
            Ok(studio) => return Ok(studio),
            Err(error) => skipped.push(error.to_string()),
        }
    }
    let mut diagnostic = format!(
        "vswhere did not find a complete Visual Studio installation with pinned MSVC {}",
        pins.msvc_toolset
    );
    if !skipped.is_empty() {
        diagnostic.push_str(&format!(". Found: {}. Finish the update in Visual Studio Installer and restart Windows if required", skipped.join("; ")));
    }
    Err(diagnostic.into())
}

fn validate_visual_studio(
    installation: PathBuf,
    version: Option<String>,
    pins: &WindowsTools,
) -> Result<VisualStudio, Box<dyn std::error::Error>> {
    let toolset_directory = installation.join("VC/Tools/MSVC").join(&pins.msvc_toolset);
    let host = toolset_directory.join("bin/Hostx64/x64");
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
        version,
        toolset_directory,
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

#[cfg(test)]
mod tests {
    use super::*;

    fn write(path: &Path) -> std::io::Result<()> {
        fs::create_dir_all(path.parent().unwrap())?;
        fs::write(path, b"fixture")
    }

    fn fixture(installation: PathBuf, version: &str, pins: &WindowsTools) -> VsInstance {
        let host = installation
            .join("VC/Tools/MSVC")
            .join(&pins.msvc_toolset)
            .join("bin/Hostx64/x64");
        write(&host.join("cl.exe")).unwrap();
        write(&host.join("link.exe")).unwrap();
        write(&installation.join("VC/Auxiliary/Build/vcvarsall.bat")).unwrap();
        VsInstance {
            installation_path: installation,
            installation_version: version.into(),
            is_complete: true,
            is_reboot_required: false,
        }
    }

    #[test]
    fn detects_msbuild_move_in_the_selected_installation() -> Result<(), Box<dyn std::error::Error>>
    {
        let temp = tempfile::tempdir()?;
        let root = dunce::canonicalize(temp.path())?;
        let pins = windows()?;
        let installed = fixture(root.join("VS"), "18.10.0.0", &pins);
        let mut updating = fixture(root.join("VS updating"), "19.0.0.0", &pins);
        updating.is_reboot_required = true;
        write(
            &updating
                .installation_path
                .join("MSBuild/Current/Bin/amd64/MSBuild.exe"),
        )?;
        let older = fixture(root.join("VS older"), "18.9.9.9", &pins);
        write(
            &older
                .installation_path
                .join("MSBuild/Current/Bin/MSBuild.exe"),
        )?;
        let old_path = installed
            .installation_path
            .join("MSBuild/Current/Bin/amd64/MSBuild.exe");
        write(&old_path)?;
        let studio = select_visual_studio(vec![older, updating, installed], &pins)?;
        let variable = OsString::from("VCTOOLSINSTALLDIR");
        let mut environment = BTreeMap::from([(variable.clone(), Some("old-toolset".into()))]);
        studio.xmake_environment(&mut environment);
        let selected = Path::new(environment[&variable].as_ref().unwrap());
        assert_eq!(
            selected,
            root.join("VS")
                .join("VC/Tools/MSVC")
                .join(&pins.msvc_toolset)
        );
        for variable in ["VCINSTALLDIR", "VSINSTALLDIR", "VCTOOLSINSTALLDIR"] {
            let value = environment[OsStr::new(variable)].as_ref().unwrap();
            assert!(value.to_string_lossy().ends_with(std::path::MAIN_SEPARATOR));
        }
        assert_eq!(studio.require_msbuild()?, old_path);
        let old_key = studio.fingerprint(Some(&old_path))?;
        let modified = fs::metadata(&old_path)?.modified()?;
        let new_path = studio.installation.join("MSBuild/18.0/Bin/MSBuild.exe");
        fs::create_dir_all(new_path.parent().unwrap())?;
        fs::rename(&old_path, &new_path)?;
        assert_eq!(fs::metadata(&new_path)?.modified()?, modified);
        assert_eq!(studio.require_msbuild()?, new_path);
        let new_key = studio.fingerprint(Some(&new_path))?;
        assert_ne!(old_key, new_key);
        assert_eq!(
            studio.fingerprint(Some(&studio.require_msbuild()?))?,
            new_key
        );
        fs::remove_file(new_path)?;
        assert!(studio.require_msbuild().is_err());
        Ok(())
    }

    #[test]
    fn reports_restart_required_when_no_complete_instance_is_available() {
        let pins = windows().unwrap();
        let instance = VsInstance {
            installation_path: "Updating VS".into(),
            installation_version: "18.10.0.0".into(),
            is_complete: false,
            is_reboot_required: true,
        };
        let result = select_visual_studio(vec![instance], &pins);
        assert!(
            matches!(result, Err(error) if error.to_string().contains("Updating VS (restart required)"))
        );
    }
}
