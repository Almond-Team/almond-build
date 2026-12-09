use crate::process::{self, Cancellation, CommandSpec};
use clap::Args;
use serde_json::{Value, json};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Args)]
pub struct Options {
    /// Lua files to check, relative to the starting directory. Defaults to the workspace manifest.
    files: Vec<PathBuf>,
    /// Also run StyLua in check and verify mode using this executable.
    #[arg(long)]
    stylua: Option<PathBuf>,
}

pub fn premake_region(lua: String) -> String {
    format!("-- stylua: ignore start\n{lua}-- stylua: ignore end\n")
}

pub fn check(start: &Path, options: Options) -> Result<Value> {
    let start = dunce::canonicalize(start)?;
    let files = if options.files.is_empty() {
        vec![super::discover(&start)?.join(super::FILE)]
    } else {
        options.files.iter().map(|file| start.join(file)).collect()
    };
    for file in &files {
        let contents = fs::read_to_string(file)?;
        let code = contents.trim_start_matches('\u{feff}');
        let result = full_moon::parse_fallible(code, full_moon::LuaVersion::lua54());
        if let Some(error) = result.errors().first() {
            let (start, _) = error.range();
            return Err(format!(
                "{}:{}:{}: {}",
                file.display(),
                start.line(),
                start.character(),
                error.error_message()
            )
            .into());
        }
    }

    let formatting = options
        .stylua
        .map(|path| {
            let config = tempfile::Builder::new().suffix(".toml").tempfile()?;
            fs::write(
                config.path(),
                include_str!("../../../../resources/quality/stylua.toml"),
            )?;
            let executable = process::find_executable(path.as_os_str(), &start)?;
            let cancellation = Cancellation::from_console()?;
            let mut args = vec![
                "--check".into(),
                "--verify".into(),
                "--syntax".into(),
                "Lua54".into(),
                "--config-path".into(),
                config.path().as_os_str().into(),
            ];
            args.extend(files.iter().map(|file| file.as_os_str().into()));
            let command = CommandSpec {
                executable,
                args,
                directory: start.clone(),
                environment: Default::default(),
                timeout: Duration::from_secs(30),
            };
            let output = command.run(
                &start.join("build/almond/logs"),
                "stylua-check-",
                &cancellation,
            )?;
            Ok::<_, Box<dyn std::error::Error>>(output.require_success(&command.executable)?)
        })
        .transpose()?;
    Ok(json!({"files": files, "lua": "5.4", "formatting": formatting}))
}
