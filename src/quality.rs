use crate::build;
use crate::model::ProjectSpec;
use crate::process::{self, Cancellation, CommandOutput, CommandSpec};
use crate::settings::Settings;
use clap::Subcommand;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeSet;
use std::ffi::{OsStr, OsString};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::Duration;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Subcommand)]
pub enum Command {
    /// Check C++ source formatting.
    Format {
        /// Apply the formatter's changes to the source files.
        #[arg(long)]
        fix: bool,
    },
    /// Check workspace-owned Lua, Python and Bazel definitions.
    Lint,
    /// Run clang-tidy against the configured compilation database.
    Analyze {
        /// Analyzer to use.
        #[arg(long, default_value = "clang-tidy")]
        tool: String,
        /// Existing compilation database or its directory.
        #[arg(long)]
        database: Option<PathBuf>,
        /// Profile to prepare when exporting the compilation database.
        #[arg(long)]
        profile: Option<String>,
        /// Restrict the exported database to an exact target.
        #[arg(long)]
        target: Option<String>,
        /// Prepare the selected profile from the local Conan cache.
        #[arg(long)]
        offline: bool,
    },
    /// Generate API documentation using Doxygen.
    Docs {
        /// Doxygen configuration, absolute or relative to the workspace.
        #[arg(long)]
        config: Option<PathBuf>,
    },
}

impl Command {
    pub fn operation(&self) -> &'static str {
        match self {
            Self::Format { .. } => "quality.format",
            Self::Lint => "quality.lint",
            Self::Analyze { .. } => "quality.analyze",
            Self::Docs { .. } => "quality.docs",
        }
    }
}

pub fn execute(root: &Path, project: &mut ProjectSpec, command: Command) -> Result<Value> {
    let cancellation = Cancellation::from_console()?;
    let settings = &project.settings;
    let local = &settings.local.quality;
    let configured = &settings.quality;
    match command {
        Command::Format { fix } => {
            let files = cpp_sources(root)?;
            if files.is_empty() {
                return Ok(json!({"files": files, "outputs": []}));
            }
            let config = Config::select(
                root,
                local
                    .clang_format_config
                    .as_deref()
                    .or(configured.clang_format_config.as_deref()),
                ".clang-format",
                include_bytes!("../resources/quality/.clang-format"),
            )?;
            let style = path_arg("--style=file:", config.path());
            let args = if fix {
                vec![style, "-i".into()]
            } else {
                vec![style, "--dry-run".into(), "--Werror".into()]
            };
            let formatter = Runner::new(root, settings, "clang-format", &cancellation)?;
            let outputs = formatter.files(&args, &files)?;
            Ok(json!({"files": files, "fixed": fix, "outputs": outputs}))
        }
        Command::Lint => lint(root, settings, &cancellation),
        Command::Analyze {
            tool,
            database,
            profile,
            target,
            offline,
        } => {
            if tool != "clang-tidy" {
                return Err(
                    format!("unsupported quality analyzer {tool:?}; use clang-tidy").into(),
                );
            }
            let config = Config::select(
                root,
                local
                    .clang_tidy_config
                    .as_deref()
                    .or(configured.clang_tidy_config.as_deref()),
                ".clang-tidy",
                include_bytes!("../resources/quality/.clang-tidy"),
            )?;
            let database = match database {
                Some(path) => {
                    let path = root.join(path);
                    if path.is_dir() {
                        path.join("compile_commands.json")
                    } else {
                        path
                    }
                }
                None if target.is_none()
                    && profile.is_none()
                    && root.join("compile_commands.json").is_file() =>
                {
                    root.join("compile_commands.json")
                }
                None => {
                    let mut options = build::Options::default();
                    options.profile = profile;
                    options.target = target;
                    options.offline = offline;
                    build::compile_database(root, project, options)?
                }
            };
            let bytes = fs::read(&database)
                .map_err(|error| format!("compilation database {}: {error}", database.display()))?;
            let (files, analysis_bytes) = analysis_database(&bytes, root)?;
            if files.is_empty() {
                return Ok(json!({"database": database, "files": files, "outputs": []}));
            }
            let mut directory = database
                .parent()
                .ok_or("compilation database has no directory")?;
            let named_database;
            if analysis_bytes.is_some()
                || database.file_name() != Some(OsStr::new("compile_commands.json"))
            {
                named_database = tempfile::tempdir()?;
                fs::write(
                    named_database.path().join("compile_commands.json"),
                    analysis_bytes.as_deref().unwrap_or(&bytes),
                )?;
                directory = named_database.path();
            }
            let args = [
                path_arg("--config-file=", config.path()),
                "-p".into(),
                directory.as_os_str().into(),
            ];
            let tidy = Runner::new(root, &project.settings, "clang-tidy", &cancellation)?;
            let outputs = tidy.files(&args, &files)?;
            Ok(json!({"database": database, "files": files, "outputs": outputs}))
        }
        Command::Docs { config } => {
            let config = root.join(
                config
                    .as_deref()
                    .or(local.doxygen_config.as_deref())
                    .or(configured.doxygen_config.as_deref())
                    .unwrap_or_else(|| Path::new("Doxyfile")),
            );
            require_file(&config)?;
            let doxygen = Runner::new(root, settings, "doxygen", &cancellation)?;
            let output = doxygen.run(vec![config.as_os_str().into()])?;
            Ok(json!({"config": config, "output": output}))
        }
    }
}

fn lint(root: &Path, settings: &Settings, cancellation: &Cancellation) -> Result<Value> {
    let local = &settings.local.quality;
    let configured = &settings.quality;
    let mut outputs = Vec::new();
    for (name, names) in [
        ("ruff", &["conanfile.py"][..]),
        ("stylua", &["almond.lua", "xmake.lua"][..]),
        (
            "buildifier",
            &[
                "BUILD",
                "BUILD.bazel",
                "MODULE.bazel",
                "WORKSPACE",
                "WORKSPACE.bazel",
            ][..],
        ),
    ] {
        let files = names
            .iter()
            .map(|name| root.join(name))
            .filter(|path| path.is_file())
            .collect::<Vec<_>>();
        if files.is_empty() {
            continue;
        }
        let config;
        let args = match name {
            "ruff" => {
                config = Config::select(
                    root,
                    local
                        .ruff_config
                        .as_deref()
                        .or(configured.ruff_config.as_deref()),
                    "ruff.toml",
                    include_bytes!("../resources/quality/ruff.toml"),
                )?;
                vec![
                    "check".into(),
                    "--config".into(),
                    config.path().as_os_str().into(),
                ]
            }
            "stylua" => {
                config = Config::select(
                    root,
                    local
                        .stylua_config
                        .as_deref()
                        .or(configured.stylua_config.as_deref()),
                    "stylua.toml",
                    include_bytes!("../resources/quality/stylua.toml"),
                )?;
                vec![
                    "--check".into(),
                    "--config-path".into(),
                    config.path().as_os_str().into(),
                ]
            }
            _ => vec!["-mode=check".into()],
        };
        let runner = Runner::new(root, settings, name, cancellation)?;
        outputs
            .push(json!({"tool": name, "files": files, "outputs": runner.files(&args, &files)?}));
    }
    Ok(json!({"checks": outputs}))
}

fn cpp_sources(root: &Path) -> Result<Vec<PathBuf>> {
    let mut files = Vec::new();
    for directory in ["src", "include", "tests"].map(|name| root.join(name)) {
        if !fs::symlink_metadata(&directory).is_ok_and(|metadata| metadata.is_dir()) {
            continue;
        }
        for entry in walkdir::WalkDir::new(directory).sort_by_file_name() {
            let entry = entry?;
            let extension = entry.path().extension().and_then(OsStr::to_str);
            if entry.file_type().is_file()
                && extension.is_some_and(|suffix| {
                    ["cpp", "cxx", "cc", "cppm", "h", "hpp", "ixx"]
                        .iter()
                        .any(|known| suffix.eq_ignore_ascii_case(known))
                })
            {
                files.push(entry.into_path());
            }
        }
    }
    Ok(files)
}

fn analysis_database(bytes: &[u8], root: &Path) -> Result<(Vec<PathBuf>, Option<Vec<u8>>)> {
    #[derive(Deserialize, Serialize)]
    struct Entry {
        directory: PathBuf,
        file: PathBuf,
        #[serde(flatten)]
        other: serde_json::Map<String, Value>,
    }
    let mut entries: Vec<Entry> =
        serde_json::from_slice(bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(bytes))?;
    let files: BTreeSet<_> = entries
        .iter()
        .map(|entry| root.join(&entry.directory).join(&entry.file))
        .collect();
    let mut changed = false;
    for entry in &mut entries {
        let Some(Value::Array(arguments)) = entry.other.get_mut("arguments") else {
            continue;
        };
        // Clang's tooling strips native depfile options. It leaves clang-cl's
        // forwarded forms in place, which can overwrite the backend's depfile.
        let mut destination = false;
        arguments.retain(|argument| {
            let value = argument.as_str().unwrap_or_default();
            if std::mem::take(&mut destination)
                && value
                    .strip_prefix("/clang:")
                    .is_some_and(|path| !path.starts_with('-'))
            {
                changed = true;
                return false;
            }
            destination = value == "/clang:-MF";
            let dependency_flag = destination || matches!(value, "/clang:-MD" | "/clang:-MMD");
            changed |= dependency_flag;
            !dependency_flag
        });
    }
    let analysis_bytes = changed.then(|| serde_json::to_vec(&entries)).transpose()?;
    Ok((files.into_iter().collect(), analysis_bytes))
}

enum Config {
    Configured(PathBuf),
    Bundled(tempfile::NamedTempFile),
}

impl Config {
    fn select(root: &Path, path: Option<&Path>, name: &str, bytes: &[u8]) -> Result<Self> {
        if let Some(path) = path {
            let path = root.join(path);
            require_file(&path)?;
            return Ok(Self::Configured(path));
        }
        let mut file = tempfile::Builder::new().suffix(name).tempfile()?;
        file.write_all(bytes)?;
        Ok(Self::Bundled(file))
    }

    fn path(&self) -> &Path {
        match self {
            Self::Configured(path) => path,
            Self::Bundled(file) => file.path(),
        }
    }
}

fn require_file(path: &Path) -> Result<()> {
    if path.is_file() {
        Ok(())
    } else {
        Err(format!("configuration file missing: {}", path.display()).into())
    }
}

fn path_arg(prefix: &str, path: &Path) -> OsString {
    let mut argument = OsString::from(prefix);
    argument.push(path);
    argument
}

struct Runner<'a> {
    root: &'a Path,
    executable: PathBuf,
    cancellation: &'a Cancellation,
    label: String,
}

impl<'a> Runner<'a> {
    fn new(
        root: &'a Path,
        settings: &Settings,
        name: &str,
        cancellation: &'a Cancellation,
    ) -> Result<Self> {
        let manifest: Value =
            serde_json::from_str(include_str!("../resources/config/windows-tools.json"))?;
        let llvm = matches!(name, "clang-format" | "clang-tidy");
        let expected = if llvm {
            &manifest["clang_version"]
        } else {
            &manifest["quality_tools"][name]["version"]
        };
        let key = format!(
            "ALMOND_{}_PATH",
            name.to_ascii_uppercase().replace('-', "_")
        );
        let executable = match std::env::var_os(&key) {
            Some(path) => process::find_executable(&path, root)?,
            None if llvm => crate::toolchain::llvm_tool(root, settings, name)?,
            None => process::find_executable(OsStr::new(name), root)?,
        };
        let runner = Self {
            root,
            executable,
            cancellation,
            label: format!("quality-{name}-"),
        };
        let expected = expected
            .as_str()
            .ok_or("missing quality tool version in the tool manifest")?;
        let version = runner.run(vec!["--version".into()])?;
        let stdout = fs::read_to_string(&version.stdout)?;
        let stderr = fs::read_to_string(&version.stderr)?;
        if !stdout
            .split_whitespace()
            .chain(stderr.split_whitespace())
            .any(|token| token.strip_prefix('v').unwrap_or(token) == expected)
        {
            return Err(format!(
                "{} did not report pinned version {expected}; see {}",
                runner.executable.display(),
                version.stdout.display()
            )
            .into());
        }
        Ok(runner)
    }

    fn files(&self, flags: &[OsString], files: &[PathBuf]) -> Result<Vec<CommandOutput>> {
        const BATCH_BYTES: usize = 12_000;
        let mut outputs = Vec::new();
        let mut args = flags.to_vec();
        let base: usize = args
            .iter()
            .map(|arg| arg.as_encoded_bytes().len() + 3)
            .sum();
        let mut length = base;
        for file in files {
            let bytes = file.as_os_str().as_encoded_bytes().len() + 3;
            if length + bytes > BATCH_BYTES && args.len() > flags.len() {
                outputs.push(self.run(args)?);
                args = flags.to_vec();
                length = base;
            }
            args.push(file.as_os_str().into());
            length += bytes;
        }
        if args.len() > flags.len() {
            outputs.push(self.run(args)?);
        }
        Ok(outputs)
    }

    fn run(&self, args: Vec<OsString>) -> Result<CommandOutput> {
        let spec = CommandSpec {
            executable: self.executable.clone(),
            directory: self.root.into(),
            args,
            environment: Default::default(),
            timeout: Duration::from_secs(900),
        };
        Ok(spec
            .run(
                &self.root.join("build/almond/logs"),
                &self.label,
                self.cancellation,
            )?
            .require_success(&spec.executable)?)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn analysis_removes_clang_cl_depfiles_and_preserves_runtime_flags() -> Result<()> {
        let input = br#"[{"directory":".","file":"one.cpp","arguments":["clang-cl","/MD","/clang:-MD","/clang:-MF","/clang:build/one.d","/std:c++20","one.cpp"]},{"directory":".","file":"two.cpp","command":"clang++ -c two.cpp"}]"#;
        let (files, output) = analysis_database(input, Path::new("."))?;
        assert_eq!(files.len(), 2);
        let database: Value = serde_json::from_slice(&output.unwrap())?;
        assert_eq!(
            database[0]["arguments"],
            json!(["clang-cl", "/MD", "/std:c++20", "one.cpp"])
        );
        assert_eq!(database[1]["command"], "clang++ -c two.cpp");
        Ok(())
    }
}
