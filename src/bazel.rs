use crate::conan::{Graph, PreparedConan};
use crate::model::{Compiler, Mode, Profile, Runtime};
use crate::process::{self, Cancellation, CommandOutput, CommandSpec};
use crate::settings::{Settings, Tool};
use serde::{Deserialize, Serialize};
use std::cell::OnceCell;
use std::collections::BTreeMap;
use std::ffi::{OsStr, OsString};
use std::path::{Component, Path, PathBuf};
use std::time::Duration;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Deserialize)]
struct Versions {
    tools: BTreeMap<String, Pin>,
}

#[derive(Deserialize)]
struct Pin {
    version: String,
    sha256: Option<String>,
}

pub struct Bazel<'a> {
    pub(crate) ide_diagnostics: bool,
    root: &'a Path,
    base: PathBuf,
    directory: PathBuf,
    executable: PathBuf,
    execution_directory: OnceCell<PathBuf>,
    config: Vec<OsString>,
    environment: BTreeMap<OsString, Option<OsString>>,
    jobs: Option<std::num::NonZeroU32>,
    repository_cache: Option<PathBuf>,
    offline: bool,
    preparing_lock: bool,
    cancellation: &'a Cancellation,
}

#[derive(Serialize)]
pub struct ConfiguredTarget {
    pub label: String,
    pub rule_class: String,
    configuration: Option<String>,
}

pub const CPP_RULES: &str = r#"kind("cc_(binary|library|test|shared_library|import) rule", //...)"#;

fn normalize_label(label: &str) -> &str {
    label
        .strip_prefix("@@")
        .filter(|path| path.starts_with("//"))
        .unwrap_or(label)
}

pub struct Rule {
    pub label: String,
    pub kind: String,
    pub inputs: Vec<String>,
    pub sources: Vec<String>,
    pub data: Vec<String>,
    pub link_options: Vec<String>,
}

#[derive(Deserialize)]
struct ConfiguredGraph {
    results: Vec<ConfiguredNode>,
}

#[derive(Deserialize)]
struct ConfiguredNode {
    target: QueryTarget,
}

#[derive(Deserialize)]
struct QueryTarget {
    rule: Option<QueryRule>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct QueryRule {
    name: String,
    rule_class: String,
    #[serde(default)]
    configured_rule_input: Vec<RuleInput>,
    #[serde(default)]
    attribute: Vec<RuleAttribute>,
}

#[derive(Deserialize)]
struct RuleInput {
    label: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct RuleAttribute {
    name: String,
    #[serde(default)]
    string_list_value: Vec<String>,
}

#[derive(Deserialize)]
struct RawTarget {
    label: String,
    executable: Option<PathBuf>,
    files: Vec<PathBuf>,
    runfiles: Vec<PathBuf>,
    headers: Vec<Header>,
    includes: Vec<PathBuf>,
    defines: Vec<String>,
}

pub struct TargetOutputs {
    pub label: String,
    pub executable: Option<PathBuf>,
    pub files: Vec<PathBuf>,
    pub runfiles: Vec<PathBuf>,
    pub headers: Vec<Header>,
    pub includes: Vec<PathBuf>,
    pub defines: Vec<String>,
}

#[derive(Deserialize)]
pub struct Header {
    pub path: PathBuf,
    pub short_path: PathBuf,
    pub is_source: bool,
}

const OUTPUTS: &str = r#"
def format(target):
    available = providers(target)
    info = available.get("DefaultInfo")
    if not info:
        return ""
    runner = info.files_to_run
    cxx = available.get("CcInfo")
    if not cxx:
        for key in available:
            if str(key).endswith("%CcInfo"):
                cxx = available[key]
                break
    context = cxx.compilation_context if cxx else None
    headers = context.direct_headers if context else []
    if type(headers) == "depset":
        headers = headers.to_list()
    return json.encode({
        "label": str(target.label),
        "executable": runner.executable.path if runner and runner.executable else None,
        "files": [file.path for file in info.files.to_list()],
        "runfiles": [file.path for file in info.default_runfiles.files.to_list()] if info.default_runfiles else [],
        "headers": [{"path": file.path, "short_path": file.short_path, "is_source": file.is_source} for file in headers],
        "includes": context.includes.to_list() + context.quote_includes.to_list() + context.system_includes.to_list() if context else [],
        "defines": context.defines.to_list() if context else [],
    })
"#;

pub fn read_targets(output: &Path) -> Result<Vec<ConfiguredTarget>> {
    let rows = std::fs::read_to_string(output)?;
    let mut targets: Vec<_> = rows
        .lines()
        .filter_map(|row| row.split_once(" rule "))
        .map(|(rule_class, entry)| {
            let (label, configuration) = entry
                .rsplit_once(" (")
                .and_then(|(label, configuration)| {
                    Some((label, Some(configuration.strip_suffix(')')?.to_owned())))
                })
                .unwrap_or((entry, None));
            ConfiguredTarget {
                rule_class: rule_class.to_owned(),
                label: label.to_owned(),
                configuration,
            }
        })
        .collect();
    targets.sort_by(|left, right| left.label.cmp(&right.label));
    Ok(targets)
}

#[derive(Deserialize)]
struct ActionGraph {
    #[serde(default)]
    actions: Vec<CompileAction>,
    #[serde(default)]
    targets: Vec<ActionTarget>,
}

#[derive(Deserialize)]
struct CompileAction {
    arguments: Vec<String>,
    #[serde(rename = "targetId")]
    target: u32,
}

#[derive(Deserialize)]
struct ActionTarget {
    id: u32,
    label: String,
}

#[derive(Serialize)]
pub struct CompileCommand {
    directory: PathBuf,
    pub file: PathBuf,
    arguments: Vec<String>,
    #[serde(skip)]
    pub target: String,
}

impl<'a> Bazel<'a> {
    pub fn new(
        root: &'a Path,
        stage: &Path,
        settings: &Settings,
        profile: &Profile,
        offline: bool,
        cancellation: &'a Cancellation,
    ) -> Result<Self> {
        let pins = crate::toolchain::windows()?;
        let visual_studio = crate::toolchain::visual_studio(root, settings, cancellation)?;
        let versions: Versions =
            serde_json::from_str(include_str!("../resources/config/windows-tools.json"))?;
        let bazel = &versions.tools["bazel"];
        let executable = settings
            .tool(Tool::Bazel, root)
            .expect("Bazelisk default")
            .value;
        let executable = process::find_executable(executable.as_os_str(), root)?;
        let mut environment = BTreeMap::from([
            (
                "BAZEL_VC".into(),
                Some(visual_studio.installation.join("VC").into_os_string()),
            ),
            (
                "BAZEL_VC_FULL_VERSION".into(),
                Some(pins.msvc_toolset.into()),
            ),
            (
                "BAZEL_WINSDK_FULL_VERSION".into(),
                Some(pins.sdk_version.into()),
            ),
            ("BAZELISK_SKIP_WRAPPER".into(), Some("true".into())),
            (
                "USE_BAZEL_VERSION".into(),
                Some(bazel.version.clone().into()),
            ),
            (
                "BAZELISK_VERIFY_SHA256".into(),
                bazel.sha256.as_deref().map(OsString::from),
            ),
        ]);
        #[cfg(windows)]
        if matches!(profile.compiler, Compiler::Msvc) {
            let driver = std::env::current_exe()?;
            environment.insert(
                "ALMOND_BAZEL_NATIVE_DRIVER_SHA256".into(),
                Some(crate::release::sha256(&driver)?.into()),
            );
            environment.insert(
                "ALMOND_BAZEL_NATIVE_DRIVER".into(),
                Some(driver.into_os_string()),
            );
        }
        let (mode, debug) = match profile.mode {
            Mode::Debug => ("dbg", true),
            _ => ("opt", false),
        };
        let runtime = match (profile.runtime, debug) {
            (Some(Runtime::Static), true) => "MTd",
            (Some(Runtime::Static), false) => "MT",
            (_, true) => "MDd",
            (_, false) => "MD",
        };
        let standard = if profile.cppstd == 23 {
            "c++latest"
        } else {
            "c++20"
        };
        let platform = match profile.compiler {
            Compiler::Msvc => "msvc",
            Compiler::ClangCl => "clang_cl",
        };
        let mut config = vec![
            format!("--compilation_mode={mode}").into(),
            format!("--platforms=//:{platform}").into(),
            "--features=-default_cpp_std".into(),
            format!("--cxxopt=/std:{standard}").into(),
            format!("--copt=/{runtime}").into(),
        ];
        if matches!(profile.mode, Mode::Debug | Mode::ReleaseDebugInfo) {
            config.push("--features=generate_pdb_file".into());
        }
        if matches!(profile.mode, Mode::ReleaseDebugInfo) {
            config.push("--copt=/Z7".into());
            config.push("--linkopt=/DEBUG".into());
        }
        if matches!(profile.compiler, Compiler::ClangCl) {
            let clang = crate::toolchain::clang(root, settings, cancellation)?;
            let llvm = clang
                .driver
                .parent()
                .and_then(Path::parent)
                .ok_or("invalid LLVM path")?;
            environment.insert("BAZEL_LLVM".into(), Some(llvm.as_os_str().into()));
            environment.insert(
                "ALMOND_BAZEL_CLANG_LINKER".into(),
                Some(clang.linker.into_os_string()),
            );
            config.extend([
                "--extra_execution_platforms=//:clang_cl".into(),
                "--extra_toolchains=@local_config_cc//:cc-toolchain-x64_windows-clang-cl".into(),
            ]);
        }
        let configured = settings.bazel();
        let runner = Self {
            root,
            base: output_base(root, stage, configured.output_root.as_deref())?,
            directory: root.to_owned(),
            executable,
            execution_directory: OnceCell::new(),
            config,
            environment,
            jobs: configured.jobs,
            repository_cache: configured.repository_cache.map(|path| root.join(path)),
            offline,
            preparing_lock: false,
            ide_diagnostics: false,
            cancellation,
        };
        let version = runner.invoke(vec!["--version".into()], "bazel-version-", false)?;
        let output = std::fs::read_to_string(version.stdout)?;
        if output.trim() != format!("bazel {}", bazel.version) {
            return Err(format!(
                "expected Bazel {}, received {}",
                bazel.version,
                output.trim()
            )
            .into());
        }
        Ok(runner)
    }

    pub fn set_packages(&mut self, conan: &PreparedConan, graph: &Graph) -> Result<()> {
        let metadata = conan
            .metadata
            .as_deref()
            .ok_or("missing native Bazel Conan metadata")?;
        let packages = metadata.join("almond-bazel-packages.json");
        graph.write_bazel_packages(metadata, &packages)?;
        self.environment.insert(
            "ALMOND_BAZEL_PACKAGES".into(),
            Some(packages.into_os_string()),
        );
        // Conan's generated BUILD files belong to external repositories. Keep recursive workspace queries out of them.
        let generated = self.root.join("build/almond/bazel");
        let mut packages = std::collections::BTreeSet::new();
        for entry in walkdir::WalkDir::new(generated).follow_links(false) {
            let entry = entry?;
            if entry.file_type().is_file()
                && matches!(entry.file_name().to_str(), Some("BUILD" | "BUILD.bazel"))
            {
                let directory = entry.path().parent().expect("build file has a package");
                let package = directory
                    .strip_prefix(self.root)?
                    .to_str()
                    .ok_or("Bazel package paths require UTF-8")?;
                packages.insert(package.replace('\\', "/"));
            }
        }
        if !packages.is_empty() {
            self.config.push(
                format!(
                    "--deleted_packages={}",
                    packages.into_iter().collect::<Vec<_>>().join(",")
                )
                .into(),
            );
        }
        Ok(())
    }

    pub fn use_managed_workspace(&mut self, directory: PathBuf, preparing_lock: bool) {
        self.environment.insert(
            "ALMOND_BAZEL_SELECTION".into(),
            Some(directory.join("almond-selection.json").into_os_string()),
        );
        self.environment.insert(
            "ALMOND_BAZEL_COMPONENTS".into(),
            Some(directory.join("almond-components.json").into_os_string()),
        );
        self.directory = directory;
        self.preparing_lock = preparing_lock;
    }

    pub fn use_module_workspace(&mut self, directory: PathBuf) {
        self.directory = directory;
    }

    pub fn add_configuration(&mut self, arguments: impl IntoIterator<Item = OsString>) {
        self.config.extend(arguments);
    }

    pub fn use_package_root(&mut self, settings: &Settings, stage: &Path) -> Result<()> {
        let path = settings
            .bazel()
            .package_cache_root
            .or_else(|| std::env::var_os("ALMOND_BAZEL_PACKAGE_CACHE").map(Into::into));
        if let Some(path) = path {
            self.base = output_base(self.root, stage, Some(&path))?;
        }
        Ok(())
    }

    pub fn module_dependencies(&self, update: bool) -> Result<()> {
        self.command(
            "mod",
            if update { "update" } else { "error" },
            vec!["deps".into()],
        )?;
        Ok(())
    }

    pub fn lockfile(&self) -> PathBuf {
        self.directory.join("MODULE.bazel.lock")
    }

    pub fn executable(&self) -> &Path {
        &self.executable
    }

    pub fn ide_paths(&self) -> [(&'static str, &Path); 2] {
        [
            ("ALMOND_BAZEL_PATH", self.executable.as_path()),
            (
                "ALMOND_BAZEL_OUTPUT_ROOT",
                self.base
                    .parent()
                    .and_then(Path::parent)
                    .expect("configured output root"),
            ),
        ]
    }

    pub fn path_in_workspace(&self, path: &Path) -> PathBuf {
        let relative = path
            .components()
            .skip_while(|component| component.as_os_str() != "_main")
            .skip(1)
            .collect::<PathBuf>();
        if relative.as_os_str().is_empty() {
            return path.to_owned();
        }
        let original = self.root.join(relative);
        if original.is_file() {
            original
        } else {
            path.to_owned()
        }
    }

    pub fn outputs(&self, query: &str) -> Result<Vec<TargetOutputs>> {
        Ok(self.outputs_with_log(query)?.0)
    }

    pub fn rules(&self, query: &str) -> Result<Vec<Rule>> {
        self.ensure_lock()?;
        let mut args = vec![
            query.into(),
            "--output=jsonproto".into(),
            "--transitions=lite".into(),
            "--noimplicit_deps".into(),
        ];
        args.extend(self.config.iter().cloned());
        let output = self.command("cquery", "error", args)?;
        let contents = std::fs::File::open(output.stdout)?;
        let graph: ConfiguredGraph = serde_json::from_reader(std::io::BufReader::new(contents))?;
        Ok(graph
            .results
            .into_iter()
            .filter_map(|row| row.target.rule)
            .map(|row| {
                let mut attributes = row
                    .attribute
                    .into_iter()
                    .map(|attribute| (attribute.name, attribute.string_list_value))
                    .collect::<BTreeMap<_, _>>();
                Rule {
                    label: normalize_label(&row.name).to_owned(),
                    kind: row.rule_class,
                    inputs: row
                        .configured_rule_input
                        .into_iter()
                        .map(|input| normalize_label(&input.label).to_owned())
                        .collect(),
                    sources: attributes.remove("srcs").unwrap_or_default(),
                    data: attributes.remove("data").unwrap_or_default(),
                    link_options: attributes.remove("linkopts").unwrap_or_default(),
                }
            })
            .collect())
    }

    fn outputs_with_log(&self, query: &str) -> Result<(Vec<TargetOutputs>, CommandOutput)> {
        self.ensure_lock()?;
        let location = self.execution_root()?;
        let temp = tempfile::NamedTempFile::with_suffix(".cquery")?;
        std::fs::write(temp.path(), OUTPUTS)?;
        let mut args = vec![
            query.into(),
            "--output=starlark".into(),
            with_value("--starlark:file", temp.path()),
        ];
        args.extend(self.config.iter().cloned());
        let output = self.command("cquery", "error", args)?;
        let data = std::fs::read_to_string(&output.stdout)?;
        let absolute = |path: PathBuf| location.join(path);
        let targets = data
            .lines()
            .filter(|line| !line.trim().is_empty())
            .map(|line| {
                let row: RawTarget = serde_json::from_str(line)?;
                Ok(TargetOutputs {
                    label: normalize_label(&row.label).to_owned(),
                    executable: row.executable.map(absolute),
                    files: row.files.into_iter().map(absolute).collect(),
                    runfiles: row.runfiles.into_iter().map(absolute).collect(),
                    headers: row
                        .headers
                        .into_iter()
                        .map(|mut header| {
                            header.path = absolute(header.path);
                            header
                        })
                        .collect(),
                    includes: row.includes.into_iter().map(absolute).collect(),
                    defines: row.defines,
                })
            })
            .collect::<Result<_>>()?;
        Ok((targets, output))
    }

    pub fn execution_root(&self) -> Result<PathBuf> {
        if let Some(directory) = self.execution_directory.get() {
            return Ok(directory.clone());
        }
        let location = self.command("info", "error", vec!["execution_root".into()])?;
        let directory = PathBuf::from(std::fs::read_to_string(location.stdout)?.trim());
        if !directory.is_absolute() {
            return Err("Bazel did not report an absolute execution_root".into());
        }
        let _ = self.execution_directory.set(directory.clone());
        Ok(directory)
    }

    fn ensure_lock(&self) -> Result<()> {
        let lockfile = self.lockfile();
        if !lockfile.try_exists()? {
            self.command("mod", "update", vec!["deps".into()])?;
            if !lockfile.is_file() {
                return Err("Bazel did not produce MODULE.bazel.lock".into());
            }
        }
        Ok(())
    }

    pub fn execute(
        &self,
        operation: &str,
        target: Option<&str>,
        arguments: Vec<OsString>,
    ) -> Result<CommandOutput> {
        self.ensure_lock()?;
        if operation == "rebuild" {
            if let Some(target) = target {
                self.clean_project(target)?;
            } else {
                self.command("clean", "error", Vec::new())?;
            }
        }
        if operation == "clean"
            && let Some(target) = target
        {
            return self.clean_project(target);
        }
        let (action, mut args) = match operation {
            "configure" | "targets" => (
                "cquery",
                vec![
                    target.unwrap_or(CPP_RULES).into(),
                    "--output=label_kind".into(),
                ],
            ),
            "clean" => ("clean", Vec::new()),
            _ => ("build", vec![target.unwrap_or("//...").into()]),
        };
        if action != "clean" {
            args.extend(self.config.iter().cloned());
        }
        args.extend(arguments);
        self.command(action, "error", args)
    }

    fn clean_project(&self, target: &str) -> Result<CommandOutput> {
        let (targets, report) = self.outputs_with_log(target)?;
        let base = dunce::canonicalize(&self.base)?;
        let mut files = BTreeMap::new();
        for result in targets {
            for path in result.files.into_iter().chain(result.executable) {
                let resolved = match dunce::canonicalize(&path) {
                    Ok(resolved) => resolved,
                    Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
                    Err(error) => return Err(error.into()),
                };
                if resolved.starts_with(&base)
                    && path
                        .components()
                        .any(|part| part.as_os_str() == "bazel-out")
                    && std::fs::symlink_metadata(&path)?.file_type().is_file()
                {
                    files.insert(resolved, path);
                }
            }
        }
        for path in files.values() {
            std::fs::remove_file(path)?;
        }
        Ok(report)
    }

    pub fn compilation_database(
        &self,
        target: Option<&str>,
        arguments: Vec<OsString>,
    ) -> Result<Vec<u8>> {
        Ok(serde_json::to_vec_pretty(
            &self.compile_actions(target, arguments)?,
        )?)
    }

    pub fn compile_actions(
        &self,
        target: Option<&str>,
        arguments: Vec<OsString>,
    ) -> Result<Vec<CompileCommand>> {
        let directory = self.execution_root()?;
        let query = format!(
            r#"mnemonic("CppCompile", deps({}))"#,
            target.unwrap_or("//...")
        );
        let mut args = vec![
            query.into(),
            "--output=jsonproto".into(),
            "--features=-compiler_param_file".into(),
        ];
        args.extend(self.config.iter().cloned());
        args.extend(arguments);
        let data = self.command("aquery", "error", args)?;
        let graph: ActionGraph = serde_json::from_slice(&std::fs::read(data.stdout)?)?;
        let labels = graph
            .targets
            .into_iter()
            .map(|row| (row.id, normalize_label(&row.label).to_owned()))
            .collect::<BTreeMap<_, _>>();
        let commands = graph
            .actions
            .into_iter()
            .map(|action| {
                let mut candidates = action.arguments.iter().skip(1).filter_map(|arg| {
                    let path = Path::new(arg);
                    let ext = path.extension()?.to_str()?.to_ascii_lowercase();
                    if matches!(
                        ext.as_str(),
                        "c" | "cc" | "cpp" | "cxx" | "c++" | "cppm" | "ixx" | "mpp"
                    ) && !(arg.starts_with(['/', '-', '@']) && path.is_relative())
                    {
                        Some(path)
                    } else {
                        None
                    }
                });
                let file = candidates
                    .next()
                    .ok_or("Bazel CppCompile action has no explicit source")?;
                if candidates.next().is_some() {
                    return Err("Bazel CppCompile action has ambiguous source inputs".into());
                }
                Ok(CompileCommand {
                    directory: directory.clone(),
                    file: directory.join(file),
                    arguments: action.arguments,
                    target: labels
                        .get(&action.target)
                        .ok_or("Bazel action target is missing")?
                        .clone(),
                })
            })
            .collect::<Result<Vec<_>>>()?;
        Ok(commands)
    }

    fn command(&self, action: &str, lock_mode: &str, args: Vec<OsString>) -> Result<CommandOutput> {
        let lock_mode = if self.preparing_lock {
            "update"
        } else {
            lock_mode
        };
        let mut complete = vec![
            "--batch".into(),
            with_value("--output_user_root", &self.base),
            action.into(),
            format!("--lockfile_mode={lock_mode}").into(),
            "--repo_contents_cache=".into(),
        ];
        if matches!(action, "build" | "run" | "cquery" | "aquery") {
            complete.push("--symlink_prefix=/".into());
        }
        if matches!(action, "build" | "test" | "run")
            && let Some(jobs) = self.jobs
        {
            complete.push(format!("--jobs={jobs}").into());
        }
        if action != "clean"
            && let Some(cache) = &self.repository_cache
        {
            complete.push(with_value("--repository_cache", cache));
        }
        if self.offline {
            complete.push("--repository_disable_download".into());
        }
        let report_diagnostics = self.ide_diagnostics && action == "build";
        if report_diagnostics {
            complete.extend(["--color=no".into(), "--curses=no".into()]);
        }
        complete.extend(args);
        self.invoke(complete, &format!("bazel-{action}-"), report_diagnostics)
    }

    fn invoke(
        &self,
        args: Vec<OsString>,
        label: &str,
        report_diagnostics: bool,
    ) -> Result<CommandOutput> {
        let spec = CommandSpec {
            executable: self.executable.clone(),
            args,
            directory: self.directory.clone(),
            environment: self.environment.clone(),
            timeout: Duration::from_secs(900),
        };
        let output = spec.run(
            &self.root.join("build/almond/logs"),
            label,
            self.cancellation,
        )?;
        if report_diagnostics {
            crate::ide::diagnostics::report(&output, &self.directory);
        }
        Ok(output.require_success(&spec.executable)?)
    }
}

fn output_base(root: &Path, stage: &Path, configured: Option<&Path>) -> Result<PathBuf> {
    let path = configured
        .map(|path| root.join(path))
        .or_else(|| std::env::var_os("ALMOND_BAZEL_OUTPUT_ROOT").map(|value| root.join(value)))
        .unwrap_or_else(|| std::env::temp_dir().join("almond-bazel"));
    if path
        .components()
        .any(|part| matches!(part, Component::ParentDir))
    {
        return Err("ALMOND_BAZEL_OUTPUT_ROOT cannot contain parent traversal".into());
    }
    let ancestor = path
        .ancestors()
        .find(|ancestor| ancestor.exists())
        .ok_or("Bazel output root has no existing ancestor")?;
    let parent = dunce::canonicalize(ancestor)?.join(path.strip_prefix(ancestor)?);
    if parent.starts_with(root) {
        return Err(
            "Bazel's output root must be outside the Bazel workspace; set ALMOND_BAZEL_OUTPUT_ROOT"
                .into(),
        );
    }
    let workspace = blake3::hash(root.as_os_str().as_encoded_bytes()).to_hex();
    let profile = stage.file_name().ok_or("Bazel stage has no profile name")?;
    Ok(parent.join(&workspace.as_str()[..12]).join(profile))
}

fn with_value(flag: &str, path: &Path) -> OsString {
    let mut argument = OsString::from(flag);
    argument.push("=");
    argument.push(OsStr::new(path));
    argument
}
pub mod managed;
#[cfg(windows)]
pub mod msvc;
