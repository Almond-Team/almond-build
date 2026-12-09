use super::Result;
use crate::process::{self, Cancellation, CommandSpec};
use crate::settings::Setting;
use crate::storage::workspace_directory;
use serde::Deserialize;
use std::collections::BTreeMap;
use std::ffi::OsStr;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::Duration;

#[derive(Deserialize)]
struct WindowsPins {
    tools: BTreeMap<String, Pin>,
    optional_tools: BTreeMap<String, Pin>,
}

#[derive(Deserialize)]
struct Pin {
    version: String,
    sha256: Option<String>,
    url: Option<String>,
    #[serde(default)]
    system_versions: Vec<String>,
}

fn pin(name: &str) -> Result<&'static Pin> {
    static PINS: OnceLock<WindowsPins> = OnceLock::new();
    let pins = PINS.get_or_init(|| {
        serde_json::from_str(include_str!(
            "../../../../resources/config/windows-tools.json"
        ))
        .expect("embedded Windows tool pins")
    });
    pins.tools
        .get(name)
        .or_else(|| pins.optional_tools.get(name))
        .ok_or_else(|| format!("unknown bootstrap tool {name:?}").into())
}

pub(super) fn cache_path(root: &Path, name: &str) -> Result<Option<PathBuf>> {
    let pin = pin(name)?;
    Ok(pin.sha256.as_ref().map(|hash| {
        root.join("build/tools")
            .join(name)
            .join(&pin.version)
            .join(hash)
            .join(format!("{name}.exe"))
    }))
}

pub(super) fn ensure(
    root: &Path,
    name: &str,
    setting: Setting,
    offline: bool,
    cancellation: &Cancellation,
) -> Result<PathBuf> {
    let pin = pin(name)?;
    let desired = cache_path(root, name)?;
    if let Some(path) = &desired
        && path.is_file()
        && setting.is_default()
    {
        return if matches_pin(path, pin)? {
            Ok(path.clone())
        } else {
            Err(format!("cached {name} has a different SHA-256: {}", path.display()).into())
        };
    }
    let installed = process::find_executable(setting.value.as_os_str(), root)
        .map_err(|error| error.into())
        .and_then(|path| {
            check_installed(root, name, &path, pin, offline, cancellation)?;
            Ok(path)
        });
    match (installed, desired) {
        (Ok(executable), _) => Ok(executable),
        (Err(error), Some(destination)) if setting.is_default() && !offline => {
            let _guard = crate::build::workspace_lock(root, cancellation)?;
            let parent = workspace_directory(
                root,
                destination.parent().expect("pinned download directory"),
            )?;
            if destination.is_file() {
                if matches_pin(&destination, pin)? {
                    return Ok(destination);
                }
                return Err(format!(
                    "cached {name} has a different SHA-256: {}; {error}",
                    destination.display()
                )
                .into());
            }
            let url = pin
                .url
                .as_deref()
                .ok_or("no download is registered for this tool")?;
            let scratch = tempfile::Builder::new()
                .prefix("download-")
                .tempdir_in(parent)?;
            let file = scratch.path().join(format!("{name}.exe"));
            let curl = process::find_executable(OsStr::new("curl.exe"), root)?;
            let spec = CommandSpec {
                executable: curl,
                directory: root.to_owned(),
                args: [
                    "--fail",
                    "--location",
                    "--silent",
                    "--show-error",
                    "--proto",
                    "=https",
                    "--proto-redir",
                    "=https",
                    "--connect-timeout",
                    "10",
                    "--max-time",
                    "180",
                    "--output",
                ]
                .into_iter()
                .map(std::ffi::OsString::from)
                .chain([file.as_os_str().into(), "--".into(), url.into()])
                .collect(),
                environment: Default::default(),
                timeout: Duration::from_secs(190),
            };
            spec.run(
                &root.join("build/almond/logs"),
                "tool-download-",
                cancellation,
            )?
            .require_success(&spec.executable)?;
            if !matches_pin(&file, pin)? {
                return Err(
                    format!("downloaded {name} {} has a different SHA-256", pin.version).into(),
                );
            }
            fs::rename(file, &destination)?;
            Ok(destination)
        }
        (Err(error), _) => Err(error),
    }
}

fn check_installed(
    root: &Path,
    name: &str,
    executable: &Path,
    pin: &Pin,
    offline: bool,
    cancellation: &Cancellation,
) -> Result<()> {
    if name == "bazel" {
        if matches_pin(executable, pin)? {
            return Ok(());
        }
        if offline {
            return Err(
                "select a verified cached Bazel executable or run env setup without --offline"
                    .into(),
            );
        }
        let launcher = self::pin("bazelisk")?;
        if !matches_pin(executable, launcher)? {
            return Err("the Bazel path does not match pinned Bazel or Bazelisk".into());
        }
    }
    let mut environment = BTreeMap::new();
    if name == "bazel" {
        environment.extend([
            ("USE_BAZEL_VERSION".into(), Some(pin.version.clone().into())),
            (
                "BAZELISK_VERIFY_SHA256".into(),
                pin.sha256.clone().map(Into::into),
            ),
            ("BAZELISK_SKIP_WRAPPER".into(), Some("true".into())),
            ("BAZELISK_BASE_URL".into(), None),
            ("BAZELISK_FORMAT_URL".into(), None),
        ]);
    }
    let spec = CommandSpec {
        executable: executable.to_owned(),
        directory: root.to_owned(),
        args: vec!["--version".into()],
        environment,
        timeout: Duration::from_secs(180),
    };
    let result = spec
        .run(
            &root.join("build/almond/logs"),
            "tool-version-",
            cancellation,
        )?
        .require_success(executable)?;
    let bytes = fs::read(&result.stdout)?;
    let banner = String::from_utf8_lossy(&bytes);
    if banner
        .split_whitespace()
        .map(|word| word.trim_start_matches('v').trim_end_matches(','))
        .any(|version| {
            version == pin.version || pin.system_versions.iter().any(|allowed| version == allowed)
        })
    {
        Ok(())
    } else {
        Err(format!(
            "{} did not report the pinned {name} version {}",
            executable.display(),
            pin.version
        )
        .into())
    }
}

fn matches_pin(executable: &Path, pin: &Pin) -> Result<bool> {
    let Some(expected) = &pin.sha256 else {
        return Ok(false);
    };
    Ok(crate::release::sha256(executable)?.eq_ignore_ascii_case(expected))
}
