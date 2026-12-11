use crate::process::{Cancellation, CommandOutput, CommandSpec};
use crate::release::sha256;
use crate::storage::workspace_directory;
use crate::{build, model::ProjectSpec};
use clap::Subcommand;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsString;
use std::fs;
use std::path::{Component, Path, PathBuf};
use std::time::Duration;

const KIND: &str = "llvm-source-coverage";
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Subcommand)]
pub enum Command {
    /// Build a binary with Clang source-coverage instrumentation.
    Build {
        /// Apply the instrumentation to this Conan host package. Repeat to select more packages.
        #[arg(long = "instrument-package", value_name = "NAME")]
        instrument_packages: Vec<String>,
        #[command(flatten)]
        options: build::Options,
    },
    /// Run an instrumented executable and record its raw LLVM profile.
    Run {
        /// LLVM source-coverage binary, relative to the workspace or absolute.
        #[arg(long)]
        binary: PathBuf,
        /// Record the identity of this declared project profile.
        #[arg(long)]
        profile: Option<String>,
        /// New directory for raw profiles and the input manifest.
        #[arg(long)]
        output: Option<PathBuf>,
        /// Arguments passed directly to the executable after --.
        #[arg(last = true, value_name = "ARG")]
        arguments: Vec<OsString>,
    },
    /// Merge raw profiles and export LLVM coverage for the identified binary.
    Report {
        /// The exact binary used for collection.
        #[arg(long)]
        binary: PathBuf,
        /// Raw-profile manifest from coverage run. May be repeated.
        #[arg(long = "profile", required = true)]
        manifests: Vec<PathBuf>,
        /// New directory for the indexed profile and JSON report.
        #[arg(long)]
        output: Option<PathBuf>,
        /// Restrict coverage to these source files.
        #[arg(long = "include")]
        include: Vec<PathBuf>,
        /// Exclude filenames matching these LLVM regular expressions.
        #[arg(long = "exclude")]
        exclude: Vec<String>,
    },
}

impl Command {
    pub fn operation(&self) -> &'static str {
        match self {
            Self::Build { .. } => "test.coverage.build",
            Self::Run { .. } => "test.coverage.run",
            Self::Report { .. } => "test.coverage.report",
        }
    }
}

#[derive(Deserialize, Serialize)]
struct Inputs {
    kind: String,
    configuration: String,
    binary_sha256: String,
    profiles: Vec<RawProfile>,
}

#[derive(Deserialize, Serialize)]
struct RawProfile {
    file: PathBuf,
    sha256: String,
}

pub fn execute(root: &Path, project: &mut ProjectSpec, command: Command) -> Result<Value> {
    if let Command::Build {
        instrument_packages,
        mut options,
    } = command
    {
        if options.target.is_none() {
            return Err("test coverage build requires --target".into());
        }
        options.instrumentation = Some(crate::instrumentation::Kind::Coverage);
        options.instrument_packages = instrument_packages;
        return Ok(serde_json::to_value(build::execute(
            root,
            project,
            build::Command::Project(options),
        )?)?);
    }
    let cancellation = Cancellation::from_console()?;
    let profdata = crate::toolchain::llvm_tool(root, &project.settings, "llvm-profdata")?;
    match command {
        Command::Build { .. } => unreachable!("coverage build already handled"),
        Command::Run {
            binary,
            profile,
            output,
            arguments,
        } => {
            let binary = binary_path(root, &binary)?;
            let (name, profile) = project.profile(profile.as_deref())?;
            let configuration = format!(
                "{name}:{}",
                blake3::hash(&serde_json::to_vec(profile)?).to_hex()
            );
            let binary_hash = sha256(&binary)?;
            let output = report_directory(root, output)?;
            let pattern = output.join("case-%p.profraw");
            let spec = CommandSpec {
                executable: binary.clone(),
                args: arguments,
                directory: root.into(),
                environment: BTreeMap::from([(
                    "LLVM_PROFILE_FILE".into(),
                    Some(pattern.into_os_string()),
                )]),
                timeout: Duration::from_secs(900),
            };
            let run = spec
                .run(
                    &root.join("build/almond/logs"),
                    "coverage-run-",
                    &cancellation,
                )?
                .require_success(&binary)?;
            let mut profiles = Vec::new();
            for entry in fs::read_dir(&output)? {
                let entry = entry?;
                let path = entry.path();
                if entry.file_type()?.is_file()
                    && path.extension().is_some_and(|ext| ext == "profraw")
                {
                    validate_profile(root, &profdata, &path, &cancellation)?;
                    profiles.push(RawProfile {
                        file: entry.file_name().into(),
                        sha256: sha256(&path)?,
                    });
                }
            }
            profiles.sort_by(|left, right| left.file.cmp(&right.file));
            if profiles.is_empty() || sha256(&binary)? != binary_hash {
                return Err(
                    "coverage collection needs raw profiles and an unchanged executable".into(),
                );
            }
            let manifest = output.join("coverage-inputs.json");
            let inputs = Inputs {
                kind: KIND.into(),
                configuration,
                binary_sha256: binary_hash,
                profiles,
            };
            crate::storage::write_if_changed(&manifest, &serde_json::to_vec_pretty(&inputs)?)?;
            Ok(json!({"manifest":manifest,"binary":binary,"output":run}))
        }
        Command::Report {
            binary,
            manifests,
            output,
            include,
            exclude,
        } => {
            let binary = binary_path(root, &binary)?;
            let binary_hash = sha256(&binary)?;
            let mut configuration = None;
            let mut profiles = BTreeSet::new();
            for manifest in manifests {
                let manifest = dunce::canonicalize(root.join(manifest))?;
                let data: Inputs = serde_json::from_slice(&fs::read(&manifest)?)?;
                if data.kind != KIND
                    || data.binary_sha256 != binary_hash
                    || configuration
                        .as_ref()
                        .is_some_and(|name| name != &data.configuration)
                {
                    return Err(format!(
                        "coverage inputs do not match {}: {}",
                        binary.display(),
                        manifest.display()
                    )
                    .into());
                }
                configuration = Some(data.configuration);
                for raw in data.profiles {
                    if raw.file.components().count() != 1
                        || !matches!(raw.file.components().next(), Some(Component::Normal(_)))
                        || raw.file.extension().is_none_or(|ext| ext != "profraw")
                    {
                        return Err("invalid raw coverage profile path".into());
                    }
                    let path = manifest
                        .parent()
                        .expect("coverage manifest directory")
                        .join(raw.file);
                    if fs::symlink_metadata(&path)?.file_type().is_symlink()
                        || sha256(&path)? != raw.sha256
                        || !profiles.insert(path)
                    {
                        return Err(
                            "coverage inputs contain a changed, linked or duplicate raw profile"
                                .into(),
                        );
                    }
                }
            }
            if profiles.is_empty() {
                return Err("coverage report needs at least one raw profile".into());
            }
            let output = report_directory(root, output)?;
            for profile in &profiles {
                validate_profile(root, &profdata, profile, &cancellation)?;
            }
            let indexed = output.join("coverage.profdata");
            let mut args = vec![
                OsString::from("merge"),
                "--sparse".into(),
                "--failure-mode=any".into(),
                "-o".into(),
                indexed.as_os_str().into(),
            ];
            args.extend(profiles.into_iter().map(PathBuf::into_os_string));
            invoke(root, &profdata, args, "coverage-merge-", &cancellation)?;
            let cov = crate::toolchain::llvm_tool(root, &project.settings, "llvm-cov")?;
            let mut input = OsString::from("--instr-profile=");
            input.push(&indexed);
            let mut args = vec![OsString::from("export"), binary.as_os_str().into(), input];
            args.extend(
                exclude
                    .iter()
                    .map(|pattern| format!("--ignore-filename-regex={pattern}").into()),
            );
            if !include.is_empty() {
                args.push("--sources".into());
                args.extend(include.iter().map(|path| root.join(path).into_os_string()));
            }
            let exported = invoke(root, &cov, args, "coverage-export-", &cancellation)?;
            let diagnostics = fs::read_to_string(&exported.stderr)?.to_ascii_lowercase();
            if diagnostics.contains("mismatched data")
                || diagnostics.contains("hash mismatch")
                || sha256(&binary)? != binary_hash
            {
                return Err(format!(
                    "LLVM coverage does not match the binary; see {}",
                    exported.stderr.display()
                )
                .into());
            }
            let mut report: Value = serde_json::from_slice(&fs::read(exported.stdout)?)?;
            report["almond"] = json!({"kind":KIND, "configuration":configuration, "binary_sha256":binary_hash,
                "included_sources":include, "excluded_patterns":exclude});
            let path = output.join("coverage.json");
            crate::storage::write_if_changed(&path, &serde_json::to_vec_pretty(&report)?)?;
            Ok(json!({"coverage":path,"profile":indexed,"binary":binary}))
        }
    }
}

fn binary_path(root: &Path, binary: &Path) -> Result<PathBuf> {
    let path = dunce::canonicalize(root.join(binary))?;
    if !path.is_file() {
        return Err("coverage executable is missing".into());
    }
    Ok(path)
}

fn report_directory(root: &Path, output: Option<PathBuf>) -> Result<PathBuf> {
    if let Some(output) = output {
        let output = root.join(output);
        fs::create_dir(&output)?;
        return Ok(dunce::canonicalize(output)?);
    }
    let parent = workspace_directory(root, Path::new("build/test/coverage"))?;
    Ok(tempfile::Builder::new()
        .prefix("run-")
        .tempdir_in(parent)?
        .keep())
}

fn validate_profile(
    root: &Path,
    tool: &Path,
    profile: &Path,
    cancellation: &Cancellation,
) -> Result<()> {
    let output = invoke(
        root,
        tool,
        vec!["show".into(), "--counts".into(), profile.as_os_str().into()],
        "coverage-profile-",
        cancellation,
    )?;
    if !fs::read_to_string(output.stdout)?.contains("Instrumentation level: Front-end") {
        return Err(format!(
            "{} is not an LLVM source coverage profile",
            profile.display()
        )
        .into());
    }
    Ok(())
}

fn invoke(
    root: &Path,
    executable: &Path,
    args: Vec<OsString>,
    label: &str,
    cancellation: &Cancellation,
) -> Result<CommandOutput> {
    let spec = CommandSpec {
        executable: executable.into(),
        directory: root.into(),
        args,
        environment: BTreeMap::new(),
        timeout: Duration::from_secs(900),
    };
    Ok(spec
        .run(&root.join("build/almond/logs"), label, cancellation)?
        .require_success(executable)?)
}
