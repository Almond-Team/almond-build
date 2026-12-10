use crate::model::{Compiler, Mode, Profile, ProjectSpec, Runtime};
use crate::process::{self, Cancellation, CommandSpec};
use crate::storage::write_if_changed;
use clap::{Args, Subcommand, ValueEnum};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsStr;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::Duration;
use toml_edit::{DocumentMut, Item, Table, value};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Subcommand)]
pub enum Feature {
    /// Show which optional integrations exist in the workspace.
    Status,
    /// Add files for an optional integration.
    Enable {
        name: Integration,
        /// Explicit executable or JavaScript entry point for OpenSpec init.
        #[arg(long)]
        openspec: Option<PathBuf>,
    },
}

#[derive(Clone, Copy, ValueEnum)]
pub enum Integration {
    Agents,
    Graphify,
    Openspec,
}

#[derive(Args)]
pub struct AddProfile {
    /// Identifier of the new profile.
    name: String,
    #[arg(long, default_value = "msvc")]
    compiler: Compiler,
    #[arg(long)]
    cppstd: Option<u16>,
    #[arg(long)]
    mode: Option<Mode>,
    #[arg(long)]
    runtime: Option<Runtime>,
}

pub fn add_ignore(root: &Path, project: &ProjectSpec, check: bool) -> Result<Value> {
    let cancellation = Cancellation::from_console()?;
    let _guard = (!check)
        .then(|| crate::build::workspace_lock(root, &cancellation))
        .transpose()?;
    let git = include_str!("../../../resources/templates/gitignore.in")
        .replace("@LOCAL_CONFIG_RULE@", "/almond.local.toml")
        .replace("@PROJECT_NAME@", &project.name);
    let mut changes = BTreeMap::from([(
        ".gitignore",
        add_patterns(&root.join(".gitignore"), &git, check)?,
    )]);
    let graphify = root.join(".graphifyignore");
    if graphify.is_file() {
        changes.insert(
            ".graphifyignore",
            add_patterns(
                &graphify,
                include_str!("../../../resources/templates/graphifyignore.in"),
                check,
            )?,
        );
    }
    Ok(serde_json::to_value(changes)?)
}

pub fn feature(root: &Path, project: &ProjectSpec, command: Feature) -> Result<Value> {
    if let Feature::Enable { name, openspec } = command {
        enable_features(root, &project.name, &[name], openspec.as_deref())?;
    }
    Ok(
        json!({"agents": root.join("AGENTS.md").is_file(), "graphify": root.join(".graphifyignore").is_file(), "openspec": has_openspec(root)}),
    )
}

pub(crate) fn enable_features(
    root: &Path,
    project_name: &str,
    integrations: &[Integration],
    openspec: Option<&Path>,
) -> Result<()> {
    let cancellation = Cancellation::from_console()?;
    let _guard = crate::build::workspace_lock(root, &cancellation)?;
    for name in integrations {
        match name {
            Integration::Agents => {
                let path = root.join("AGENTS.md");
                if !path.try_exists()? {
                    let mut staged = tempfile::NamedTempFile::new_in(root)?;
                    staged.write_all(
                        include_str!("../../../resources/templates/AGENTS.md.in")
                            .replace("@PROJECT_NAME@", project_name)
                            .as_bytes(),
                    )?;
                    staged.persist_noclobber(path)?;
                }
            }
            Integration::Graphify => {
                add_patterns(
                    &root.join(".graphifyignore"),
                    include_str!("../../../resources/templates/graphifyignore.in"),
                    false,
                )?;
            }
            Integration::Openspec if !has_openspec(root) => {
                let mut args = Vec::new();
                let executable = if let Some(script) =
                    openspec.filter(|path| path.extension() == Some(OsStr::new("js")))
                {
                    args.push(dunce::canonicalize(root.join(script))?.into_os_string());
                    process::find_executable(OsStr::new("node"), root)?
                } else {
                    let path = openspec.unwrap_or_else(|| Path::new("openspec"));
                    process::find_executable(path.as_os_str(), root)?
                };
                args.extend(["init".into(), "--tools".into(), "codex".into()]);
                let spec = CommandSpec {
                    executable,
                    directory: root.into(),
                    args,
                    environment: Default::default(),
                    timeout: Duration::from_secs(60),
                };
                spec.run(
                    &root.join("build/almond/logs"),
                    "openspec-init-",
                    &cancellation,
                )?
                .require_success(&spec.executable)?;
                if !has_openspec(root) {
                    return Err("OpenSpec did not create its configuration in the workspace".into());
                }
            }
            Integration::Openspec => {}
        }
    }
    Ok(())
}

pub fn add_profile(root: &Path, project: &ProjectSpec, options: AddProfile) -> Result<Value> {
    crate::manifest::profile_identifier(&options.name)?;
    if project.profiles.contains_key(&options.name) {
        return Err(format!("profile {:?} already exists", options.name).into());
    }
    let mode = options
        .mode
        .or_else(|| {
            if project
                .legacy
                .as_ref()
                .is_some_and(|legacy| legacy.schema != Some(2))
            {
                Some(Mode::Debug)
            } else {
                Mode::from_name(&options.name)
            }
        })
        .ok_or("a custom profile needs --mode")?;
    let cppstd = options.cppstd.unwrap_or(project.cppstd);
    if !matches!(cppstd, 20 | 23) {
        return Err("--cppstd must be 20 or 23".into());
    }
    let profile = Profile {
        compiler: options.compiler,
        cppstd,
        mode,
        runtime: options.runtime,
        options: Default::default(),
    };
    profile.windows_x64()?;
    if project.legacy.is_some() {
        return edit_legacy(root, |document| {
            let profiles = document
                .entry("profiles")
                .or_insert(Item::Table(Table::new()));
            let profiles = profiles.as_table_mut().ok_or("profiles must be a table")?;
            if profiles.contains_key(&options.name) {
                return Err("this profile was declared while the command was running".into());
            }
            let mut row = Table::new();
            row["compiler"] = value(enum_name(profile.compiler)?);
            row["mode"] = value(enum_name(profile.mode)?);
            if options.cppstd.is_some() {
                row["cppstd"] = value(i64::from(cppstd));
            }
            if let Some(runtime) = profile.runtime {
                row["runtime"] = value(enum_name(runtime)?);
            }
            profiles.insert(&options.name, Item::Table(row));
            Ok(())
        });
    }
    let mut declaration = format!(
        "profile {}\n    compiler {}\n    mode {}\n",
        crate::lua_text::quoted(&options.name),
        serde_json::to_string(&profile.compiler)?,
        serde_json::to_string(&profile.mode)?
    );
    if options.cppstd.is_some() {
        declaration.push_str(&format!("    cppstd({cppstd})\n"));
    }
    if let Some(runtime) = profile.runtime {
        declaration.push_str(&format!(
            "    runtime {}\n",
            serde_json::to_string(&runtime)?
        ));
    }
    Ok(json!({"status":"manual", "file":root.join("almond.lua"), "declaration":declaration}))
}

pub fn default_profile(root: &Path, project: &ProjectSpec, name: &str) -> Result<Value> {
    project.profile(Some(name))?;
    if project.legacy.is_some() {
        return edit_legacy(root, |document| {
            document["project"]["default_profile"] = value(name);
            Ok(())
        });
    }
    Ok(json!({"status":"manual", "file":root.join("almond.lua"),
             "declaration":format!("    defaultprofile {}\n", crate::lua_text::quoted(name))}))
}

fn enum_name(value: impl serde::Serialize) -> Result<String> {
    Ok(serde_json::to_value(value)?
        .as_str()
        .ok_or("expected a profile field name")?
        .to_owned())
}

fn edit_legacy(root: &Path, edit: impl FnOnce(&mut DocumentMut) -> Result<()>) -> Result<Value> {
    let cancellation = Cancellation::from_console()?;
    let _guard = crate::build::workspace_lock(root, &cancellation)?;
    let path = root.join("almond.toml");
    let previous = fs::read_to_string(&path)?;
    let mut document = previous.parse::<DocumentMut>()?;
    edit(&mut document)?;
    let text = document.to_string();
    crate::manifest::read_legacy(&text)?;
    if fs::read_to_string(&path)? != previous {
        return Err("almond.toml changed during the operation; retry".into());
    }
    write_if_changed(&path, text.as_bytes())?;
    Ok(json!({"status":"applied","file":path,"changed":text != previous}))
}

fn has_openspec(root: &Path) -> bool {
    ["openspec/config.yaml", "openspec/config.yml"]
        .into_iter()
        .any(|name| root.join(name).is_file())
}

fn add_patterns(path: &Path, rules: &str, check: bool) -> Result<Vec<String>> {
    if fs::symlink_metadata(path).is_ok_and(|metadata| !metadata.is_file()) {
        return Err(format!("expected a regular ignore file at {}", path.display()).into());
    }
    let previous = match fs::read(path) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Vec::new(),
        Err(error) => return Err(error.into()),
    };
    let bom = b"\xef\xbb\xbf";
    let text = std::str::from_utf8(previous.strip_prefix(bom).unwrap_or(&previous))?;
    let newline = if text.contains("\r\n") { "\r\n" } else { "\n" };
    let existing: BTreeSet<_> = text.lines().collect();
    let added: Vec<_> = rules
        .lines()
        .filter(|rule| !rule.is_empty() && !existing.contains(rule))
        .map(str::to_owned)
        .collect();
    if !check && !added.is_empty() {
        let mut output = if previous.starts_with(bom) {
            bom.to_vec()
        } else {
            Vec::new()
        };
        output.extend(
            format!(
                "# Almond Build generated paths{newline}{}{newline}",
                added.join(newline)
            )
            .as_bytes(),
        );
        if !text.is_empty() {
            output.extend(newline.as_bytes());
            output.extend(text.as_bytes());
        }
        write_if_changed(path, &output)?;
    }
    Ok(added)
}
