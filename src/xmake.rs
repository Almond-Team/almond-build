use crate::conan::{CppInfo, Graph, PreparedConan};
use crate::managed;
use crate::model::{
    ExtensionBackend, Mode, Profile, ProjectSpec, ResolvedProject, Runtime, TargetKind, Visibility,
};
use crate::process::{self, Cancellation, CommandOutput, CommandSpec};
use crate::settings::{Settings, Tool};
use crate::storage::{self, write_if_changed};
use crate::toolchain::{self, Clang, VisualStudio};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::{OsStr, OsString};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

pub struct Xmake<'a> {
    pub(crate) ide_diagnostics: bool,
    root: &'a Path,
    stage: &'a Path,
    tool: PathBuf,
    cancellation: &'a Cancellation,
    native: Option<Native>,
    clang: Option<&'a Clang>,
    environment: BTreeMap<OsString, Option<OsString>>,
    configured: crate::settings::Xmake,
    toolchain: Option<String>,
}

struct Native {
    directory: PathBuf,
    toolchain: NativeToolchain,
}

#[derive(Deserialize)]
struct NativeToolchain {
    arch: String,
    platform: String,
    toolchain: String,
    mode: String,
    crt: String,
    driver: PathBuf,
    linker: PathBuf,
    toolset: String,
    sdk: String,
    builddir: PathBuf,
}

#[derive(Deserialize, Serialize)]
pub struct NativeTarget {
    pub name: String,
    pub kind: String,
    pub output: Option<PathBuf>,
    pub rundir: Option<PathBuf>,
    pub sources: Vec<PathBuf>,
    pub headers: Vec<PathBuf>,
    pub dependencies: Vec<String>,
    pub includes: Vec<String>,
    pub defines: Vec<String>,
    pub group: Option<String>,
    pub system_links: Vec<String>,
    pub conan_components: Vec<String>,
}

impl<'a> Xmake<'a> {
    pub fn new(
        root: &'a Path,
        stage: &'a Path,
        metadata: Option<&Path>,
        clang: Option<&'a Clang>,
        settings: &Settings,
        cancellation: &'a Cancellation,
        visual_studio: Option<&VisualStudio>,
    ) -> Result<Self> {
        let mut environment = metadata
            .map(|directory| process::conan_environment(directory, cancellation))
            .transpose()?
            .unwrap_or_default();
        let detected = (cfg!(windows) && visual_studio.is_none())
            .then(|| toolchain::visual_studio(root, settings, cancellation))
            .transpose()?;
        let toolchain = visual_studio
            .or(detected.as_ref())
            .map(|studio| {
                studio.xmake_environment(&mut environment);
                studio.fingerprint(studio.msbuild().as_deref())
            })
            .transpose()?;
        if let Some(clang) = clang {
            // Xmake probes the driver by name even when --cc specifies its full path.
            clang.add_to_path(&mut environment)?;
        }
        let native = metadata
            .map(|directory| -> Result<_> {
                let toolchain =
                    serde_json::from_slice(&fs::read(directory.join("almond-toolchain.json"))?)?;
                Ok(Native {
                    directory: directory.to_owned(),
                    toolchain,
                })
            })
            .transpose()?;
        let tool = settings
            .tool(Tool::Xmake, root)
            .expect("Xmake default")
            .value;
        Ok(Self {
            ide_diagnostics: false,
            root,
            stage,
            tool: process::find_executable(tool.as_os_str(), root)?,
            cancellation,
            native,
            clang,
            environment,
            configured: settings.xmake(),
            toolchain,
        })
    }

    pub fn prepare(
        &self,
        project: &ProjectSpec,
        resolved: &ResolvedProject<'_>,
        graph: &Graph,
        conan: &mut PreparedConan,
        configure_arguments: Vec<OsString>,
    ) -> Result<CommandOutput> {
        let config_receipt = self.stage.join("xmake-config-receipt.json");
        let receipt = fs::read(&config_receipt)
            .ok()
            .and_then(|bytes| serde_json::from_slice::<ConfigReceipt>(&bytes).ok());
        let new_toolchain = self.toolchain.is_some()
            && self.toolchain.as_deref()
                != receipt.as_ref().and_then(|row| row.toolchain.as_deref());
        if let Some(native) = &self.native {
            let pins = &native.toolchain;
            let builddir = self.build_directory();
            let mut args = vec![
                format!("--plat={}", pins.platform).into(),
                format!("--arch={}", pins.arch).into(),
                format!("--toolchain={}", pins.toolchain).into(),
                format!("--mode={}", pins.mode).into(),
                format!("--runtimes={}", pins.crt).into(),
                equals_path("--builddir", &builddir),
                equals_path("--cc", &pins.driver),
                equals_path("--cxx", &pins.driver),
                equals_path("--ld", &pins.linker),
                format!("--vs_toolset={}", pins.toolset).into(),
                format!("--vs_sdkver={}", pins.sdk).into(),
                equals_path("--almond_conan_dir", &native.directory),
            ];
            args.extend(configure_arguments);
            return self.configure(args, "xmake-native-configure-", None, new_toolchain);
        }
        let script = render(self.root, self.stage, project, resolved, graph)?;
        let script_path = self.stage.join("xmake.lua");
        let inventory = self.stage.join("managed-inventory.json");
        let input_key = managed::input_key(self.root, project, resolved, &self.tool)?;
        let default_args = configure_arguments.is_empty();
        if !new_toolchain
            && conan.reused
            && default_args
            && fs::read(&script_path).is_ok_and(|bytes| bytes == script.as_bytes())
            && fs::read_to_string(managed::stamp(self.stage)).is_ok_and(|value| value == input_key)
            && self
                .stage
                .join("xmake-config/.xmake/windows/x64/xmake.conf")
                .is_file()
            && let Some(receipt) =
                receipt.filter(|row| row.key.as_deref() == Some(input_key.as_str()))
        {
            return Ok(receipt.output);
        }
        let builddir = artifacts(self.root, self.stage, &project.settings);
        let windows = crate::toolchain::windows()?;
        let profile = resolved.configuration;
        let mut args = vec![
            "--plat=windows".into(),
            "--arch=x64".into(),
            if self.clang.is_some() {
                "--toolchain=clang-cl"
            } else {
                "--toolchain=msvc"
            }
            .into(),
            format!("--mode={}", mode(profile.mode)).into(),
            format!("--runtimes={}", runtime(profile)).into(),
            format!("--vs_toolset={}", windows.msvc_toolset).into(),
            format!("--vs_sdkver={}", windows.sdk_version).into(),
            equals_path("--builddir", &builddir),
        ];
        if let Some(clang) = self.clang {
            args.extend([
                equals_path("--cc", &clang.driver),
                equals_path("--cxx", &clang.driver),
                equals_path("--ld", &clang.linker),
                equals_path("--sh", &clang.linker),
                equals_path("--ar", &clang.archive),
            ]);
        }
        args.extend(configure_arguments);
        let mut files = std::mem::take(&mut conan.generated);
        files.insert(script_path, script.into_bytes());
        files.insert(managed::stamp(self.stage), input_key.as_bytes().to_vec());
        storage::preflight(self.root, &inventory, &files)?;
        let changed = files
            .iter()
            .any(|(path, bytes)| fs::read(path).ok().as_ref() != Some(bytes));
        if changed {
            let scratch = tempfile::Builder::new()
                .prefix("xmake-candidate-")
                .tempdir_in(self.stage)?;
            let scratch_script = files
                .get(&self.stage.join("xmake.lua"))
                .expect("planned script");
            fs::write(scratch.path().join("xmake.lua"), scratch_script)?;
            self.run_configured(
                "f",
                args.clone(),
                "xmake-validate-",
                scratch.path(),
                scratch.path().join("config"),
            )?;
            let mut active = crate::manifest::read(self.root)?;
            active.settings.cli = project.settings.cli.clone();
            active.cli_options = project.cli_options.clone();
            let actual =
                active.resolve(Some(resolved.profile), resolved.backend, &BTreeMap::new())?;
            if managed::input_key(self.root, &active, &actual, &self.tool)? != input_key {
                return Err(
                    "managed inputs changed during configuration; retry the operation".into(),
                );
            }
        }
        storage::publish(self.root, &inventory, files)?;
        self.configure(
            args,
            "xmake-configure-",
            default_args.then_some(input_key),
            new_toolchain,
        )
    }

    fn configure(
        &self,
        mut args: Vec<OsString>,
        label: &str,
        key: Option<String>,
        new_toolchain: bool,
    ) -> Result<CommandOutput> {
        if new_toolchain {
            args.insert(0, "-c".into());
        }
        let output = self.run("f", args, label)?;
        let receipt = ConfigReceipt {
            key,
            toolchain: self.toolchain.clone(),
            output,
        };
        write_if_changed(
            &self.stage.join("xmake-config-receipt.json"),
            &serde_json::to_vec(&receipt)?,
        )?;
        Ok(receipt.output)
    }

    pub fn build(
        &self,
        target: Option<&str>,
        arguments: Vec<OsString>,
        rebuild: bool,
    ) -> Result<CommandOutput> {
        let mut args = Vec::new();
        if rebuild {
            args.push("--rebuild".into());
        }
        args.extend(arguments);
        args.extend(target.map(Into::into));
        self.run("build", args, "xmake-build-")
    }

    pub fn build_directory(&self) -> PathBuf {
        if self.configured.output_root.is_none()
            && let Some(native) = &self.native
        {
            return native.toolchain.builddir.clone();
        }
        artifact_directory(
            self.root,
            self.stage,
            self.configured.output_root.as_deref(),
        )
    }

    pub fn run_target(&self, target: &str, arguments: Vec<OsString>) -> Result<CommandOutput> {
        let mut args = vec![target.into()];
        args.extend(arguments);
        self.run("run", args, "xmake-run-")
    }

    pub fn clean(&self, target: Option<&str>, arguments: Vec<OsString>) -> Result<CommandOutput> {
        let mut args = arguments;
        args.extend(target.map(Into::into));
        self.run("clean", args, "xmake-clean-")
    }

    pub fn install(
        &self,
        target: Option<&str>,
        prefix: &Path,
        arguments: Vec<OsString>,
    ) -> Result<CommandOutput> {
        let mut args = vec![OsString::from("-o"), prefix.as_os_str().into()];
        args.extend(arguments);
        args.extend(target.map(Into::into));
        self.run("install", args, "xmake-install-")
    }

    pub fn targets(&self) -> Result<Vec<NativeTarget>> {
        let script = self.stage.join("almond-native-targets.lua");
        write_if_changed(&script, include_bytes!("xmake_metadata.lua"))?;
        let temporary = tempfile::tempdir_in(self.stage)?;
        let result = temporary.path().join("targets.json");
        self.run(
            "lua",
            vec![script.into_os_string(), result.as_os_str().into()],
            "xmake-native-targets-",
        )?;
        Ok(serde_json::from_slice(&fs::read(result)?)?)
    }

    pub fn compilation_database(&self) -> Result<Vec<u8>> {
        let output = tempfile::tempdir_in(self.stage)?;
        self.run(
            "project",
            vec![
                "-k".into(),
                "compile_commands".into(),
                output.path().as_os_str().into(),
            ],
            "xmake-compile-database-",
        )?;
        let bytes = fs::read(output.path().join("compile_commands.json"))?;
        let _: Vec<serde_json::Value> = serde_json::from_slice(&bytes)?;
        Ok(bytes)
    }

    fn run(&self, action: &str, args: Vec<OsString>, label: &str) -> Result<CommandOutput> {
        let project = if self.native.is_some() {
            self.root
        } else {
            self.stage
        };
        self.run_configured(
            action,
            args,
            label,
            project,
            self.stage.join("xmake-config"),
        )
    }

    fn run_configured(
        &self,
        action: &str,
        args: Vec<OsString>,
        label: &str,
        project: &Path,
        config: PathBuf,
    ) -> Result<CommandOutput> {
        let mut arguments = vec![
            action.into(),
            "-P".into(),
            project.as_os_str().into(),
            "-y".into(),
        ];
        let report_diagnostics = self.ide_diagnostics && action == "build";
        if report_diagnostics {
            arguments.push("--diagnosis".into());
        }
        if action == "build" {
            if let Some(jobs) = self.configured.jobs {
                arguments.push(format!("--jobs={jobs}").into());
            }
            if let Some(jobs) = self.configured.link_jobs {
                arguments.push(format!("--linkjobs={jobs}").into());
            }
        }
        if matches!(action, "build" | "f") && self.configured.verbose == Some(true) {
            arguments.push("-v".into());
        }
        if action == "f" {
            if let Some(enabled) = self.configured.cache.enabled {
                arguments.push(if enabled { "--ccache=y" } else { "--ccache=n" }.into());
            }
            if let Some(path) = &self.configured.cache.directory {
                arguments.push(equals_path("--ccachedir", &self.root.join(path)));
            }
        }
        arguments.extend(args);
        let mut environment = self.environment.clone();
        if report_diagnostics {
            environment.insert("XMAKE_IN_VSTUDIO".into(), Some("1".into()));
            environment.insert("XMAKE_COLORTERM".into(), Some("nocolor".into()));
        }
        let mut global = self.root.join("build/xmake-global");
        if let Some(key) = &self.toolchain {
            global.push(key);
        }
        environment.extend([
            ("XMAKE_CONFIGDIR".into(), Some(config.into_os_string())),
            ("XMAKE_GLOBALDIR".into(), Some(global.into_os_string())),
        ]);
        if self.native.is_none() {
            environment.insert(
                "ALMOND_MANAGED_XMAKE_STAGE".into(),
                Some(path_text(self.stage)?.into()),
            );
        }
        let spec = CommandSpec {
            executable: self.tool.clone(),
            directory: project.to_owned(),
            args: arguments,
            timeout: Duration::from_secs(900),
            environment,
        };
        let output = spec.run(
            &self.root.join("build/almond/logs"),
            label,
            self.cancellation,
        )?;
        if report_diagnostics {
            crate::ide::diagnostics::report(&output, project);
        }
        Ok(output.require_success(&spec.executable)?)
    }
}

#[derive(Deserialize, Serialize)]
struct ConfigReceipt {
    key: Option<String>,
    #[serde(default)]
    toolchain: Option<String>,
    output: CommandOutput,
}

fn equals_path(option: &str, path: &Path) -> OsString {
    let mut argument = OsString::from(option);
    argument.push("=");
    argument.push(path);
    argument
}

pub fn artifacts(root: &Path, stage: &Path, settings: &Settings) -> PathBuf {
    artifact_directory(root, stage, settings.xmake().output_root.as_deref())
}

fn artifact_directory(root: &Path, stage: &Path, configured: Option<&Path>) -> PathBuf {
    let Some(path) = configured else {
        return stage.join("artifacts");
    };
    let owner = blake3::hash(root.as_os_str().as_encoded_bytes()).to_hex();
    root.join(path)
        .join(&owner.as_str()[..12])
        .join(stage.file_name().expect("profile stage"))
}

pub(crate) fn render(
    root: &Path,
    stage: &Path,
    project: &ProjectSpec,
    resolved: &ResolvedProject<'_>,
    graph: &Graph,
) -> Result<String> {
    let mut lua = String::new();
    call(&mut lua, "set_project", [&project.name], "", "");
    call(
        &mut lua,
        "set_targetdir",
        [path_text(
            &artifacts(root, stage, &project.settings).join("bin"),
        )?],
        "",
        "",
    );
    call(
        &mut lua,
        "set_languages",
        [&format!("cxx{}", resolved.configuration.cppstd)],
        "",
        "",
    );
    call(
        &mut lua,
        "add_rules",
        ["mode.debug", "mode.release", "mode.releasedbg"],
        "",
        "",
    );
    render_preparation_guard(&mut lua, root, stage, project, resolved)?;
    let active = resolved
        .extensions
        .iter()
        .filter(|(_, row)| row.backend == ExtensionBackend::Xmake)
        .map(|(id, row)| Ok((id, (row, crate::project_files::extension_paths(root, row)?))))
        .collect::<Result<BTreeMap<_, _>>>()?;
    let includes = active
        .values()
        .map(|(_, (source, _))| path_text(source))
        .collect::<Result<BTreeSet<_>>>()?;
    call(&mut lua, "includes", includes, "", "");
    if !active.is_empty() {
        lua.push_str(include_str!("xmake_extension.lua"));
    }
    for (name, target) in &resolved.targets {
        let kind = match target.kind.ok_or("unvalidated target")? {
            TargetKind::HeaderOnly => "headeronly",
            TargetKind::Static | TargetKind::Library => "static",
            TargetKind::Shared => "shared",
            TargetKind::Executable | TargetKind::Test | TargetKind::Benchmark => "binary",
        };
        let alias = target.name(name);
        let (fields, object) = match crate::project_files::split_precompiled_sources(root, target)?
        {
            Some((included, excluded)) => {
                let hash = blake3::hash(alias.as_bytes()).to_hex();
                let object = format!("__almond_pch_excluded_{}", &hash[..16]);
                if resolved
                    .targets
                    .iter()
                    .any(|(name, target)| target.name(name) == object)
                {
                    return Err(format!(
                        "target {object:?} collides with an internal object target"
                    )
                    .into());
                }
                let mut objects = target.fields.clone();
                objects.sources = excluded;
                objects.exclude_sources.clear();
                objects.winresources.clear();
                objects.resources.clear();
                objects.pch = None;
                render_target(
                    &mut lua,
                    root,
                    resolved,
                    graph,
                    XmakeTarget {
                        name,
                        alias: &object,
                        kind: "object",
                        fields: &objects,
                        object: None,
                        extensions: Vec::new(),
                    },
                )?;
                let mut fields = target.fields.clone();
                fields.sources = included;
                fields.exclude_sources.clear();
                (std::borrow::Cow::Owned(fields), Some(object))
            }
            None => (std::borrow::Cow::Borrowed(&target.fields), None),
        };
        let extensions = active
            .iter()
            .filter(|(_, (row, _))| row.targets.contains(name))
            .map(|(id, (row, (_, inputs)))| Attachment {
                id,
                rule: row,
                inputs,
                directory: extension_directory(stage, alias, id),
            })
            .collect();
        render_target(
            &mut lua,
            root,
            resolved,
            graph,
            XmakeTarget {
                name,
                alias,
                kind,
                fields: &fields,
                object: object.as_deref(),
                extensions,
            },
        )?;
    }
    Ok(lua)
}

fn render_preparation_guard(
    lua: &mut String,
    root: &Path,
    stage: &Path,
    project: &ProjectSpec,
    resolved: &ResolvedProject<'_>,
) -> Result<()> {
    let exe = crate::lua_text::quoted(&path_text(&std::env::current_exe()?)?);
    let marker = crate::lua_text::quoted(&path_text(stage)?);
    let mut args = vec![
        "--workspace".to_owned(),
        path_text(root)?,
        "--non-interactive".into(),
        "--format".into(),
        "human".into(),
        "project".into(),
        "generate".into(),
        "--check".into(),
        "--backend".into(),
        "xmake".into(),
        "--profile".into(),
        resolved.profile.into(),
    ];
    for (flag, path) in project.settings.cli.arguments() {
        args.extend([flag.to_owned(), path_text(&root.join(path))?]);
    }
    for (name, value) in &project.cli_options {
        let value = match value {
            crate::model::OptionValue::Bool(value) => value.to_string(),
            crate::model::OptionValue::Text(value) => value.clone(),
        };
        args.extend(["--option".into(), format!("{name}={value}")]);
    }
    let arguments = args
        .iter()
        .map(|value| crate::lua_text::quoted(value))
        .collect::<Vec<_>>()
        .join(", ");
    lua.push_str(&format!(
        "local almond_preparation_checked = false\nrule(\"almond.prepared\")\n    before_build(function ()\n        if not almond_preparation_checked and os.getenv(\"ALMOND_MANAGED_XMAKE_STAGE\") ~= {marker} then\n            os.execv({exe}, {{{arguments}}})\n            almond_preparation_checked = true\n        end\n    end)\nrule_end()\n"
    ));
    call(lua, "add_rules", ["almond.prepared"], "", "");
    Ok(())
}

pub fn extension_directory(stage: &Path, alias: &str, id: &str) -> PathBuf {
    stage.join("artifacts/gen").join(alias).join(id)
}

struct Attachment<'a> {
    id: &'a str,
    rule: &'a crate::model::Extension,
    inputs: &'a [PathBuf],
    directory: PathBuf,
}

struct XmakeTarget<'a> {
    name: &'a str,
    alias: &'a str,
    kind: &'static str,
    fields: &'a crate::model::TargetFields,
    object: Option<&'a str>,
    extensions: Vec<Attachment<'a>>,
}

fn render_target(
    lua: &mut String,
    root: &Path,
    resolved: &ResolvedProject<'_>,
    graph: &Graph,
    target: XmakeTarget<'_>,
) -> Result<()> {
    call(lua, "target", [target.alias], "", "");
    call(lua, "set_kind", [target.kind], "    ", "");
    call(lua, "set_rundir", [&path_text(root)?], "    ", "");
    let fields = target.fields;
    for (command, paths, flags) in [
        ("add_files", &fields.sources, ""),
        ("remove_files", &fields.exclude_sources, ""),
        ("add_headerfiles", &fields.headers, ""),
        (
            "add_includedirs",
            &fields.public_includes,
            ", {public = true}",
        ),
        ("add_includedirs", &fields.private_includes, ""),
        ("add_installfiles", &fields.resources, ""),
        ("add_files", &fields.winresources, ""),
    ] {
        let values = paths
            .iter()
            .map(|path| path_text(&root.join(path)).map(|path| path.replace("**/", "**")))
            .collect::<Result<Vec<_>>>()?;
        call(lua, command, values, "    ", flags);
    }
    if let Some(pch) = &fields.pch {
        let header = root.join(&pch.header);
        if !header.is_file() {
            return Err(format!("precompiled header does not exist: {}", header.display()).into());
        }
        call(lua, "set_pcxxheader", [path_text(&header)?], "    ", "");
    }
    if let Some(object) = target.object {
        call(lua, "add_deps", [object], "    ", ", {inherit = false}");
    }
    for (deps, flags) in [
        (&fields.deps, ""),
        (&fields.public_deps, ", {inherit = true, public = true}"),
    ] {
        let deps = deps.iter().map(|name| resolved.targets[name].name(name));
        call(lua, "add_deps", deps, "    ", flags);
    }
    for (command, values, flags) in [
        ("add_sysincludedirs", &fields.external_includes, ""),
        ("add_linkdirs", &fields.library_dirs, ""),
        ("add_syslinks", &fields.syslinks, ""),
        ("add_cflags", &fields.cflags, ""),
        ("add_cxxflags", &fields.cxxflags, ""),
        ("add_defines", &fields.public_defines, ", {public = true}"),
        ("add_defines", &fields.private_defines, ""),
    ] {
        call(lua, command, values, "    ", flags);
    }
    for requirement in &resolved.dependencies.host {
        let (package, _) = requirement
            .reference
            .split_once('/')
            .ok_or("invalid Conan reference")?;
        for binding in requirement
            .bindings
            .iter()
            .filter(|binding| binding.target == target.name)
        {
            for usage in graph.usage(package, binding)? {
                render_usage(lua, usage, binding.visibility);
            }
        }
    }
    let mut ids = Vec::new();
    let mut outputs = Vec::new();
    for extension in target.extensions {
        ids.push(extension.id);
        let prefix = format!("almond.extension.{}", extension.id);
        for (key, values) in [
            ("directory", vec![path_text(&extension.directory)?]),
            (
                "inputs",
                extension
                    .inputs
                    .iter()
                    .map(|path| path_text(path))
                    .collect::<Result<_>>()?,
            ),
            ("outputs", extension.rule.outputs.clone()),
        ] {
            if !values.is_empty() {
                let key = format!("{prefix}.{key}");
                call(
                    lua,
                    "set_values",
                    std::iter::once(key).chain(values),
                    "    ",
                    "",
                );
            }
        }
        call(
            lua,
            "add_includedirs",
            [path_text(&extension.directory)?],
            "    ",
            "",
        );
        for output in &extension.rule.outputs {
            let path = extension.directory.join(output);
            match crate::project_files::generated_kind(&path) {
                crate::project_files::ItemKind::Source
                | crate::project_files::ItemKind::Resource => {
                    call(
                        lua,
                        "add_files",
                        [path_text(&path)?],
                        "    ",
                        ", {always_added = true}",
                    );
                }
                _ => {}
            }
            outputs.push(path);
        }
        call(lua, "add_rules", [&extension.rule.symbol], "    ", "");
    }
    if !ids.is_empty() {
        call(lua, "add_rules", ["almond.extension.contract"], "    ", "");
        call(
            lua,
            "set_values",
            std::iter::once("almond.contract.extensions").chain(ids),
            "    ",
            "",
        );
        let standard = format!("c++{}", resolved.configuration.cppstd);
        for (key, values) in [
            ("kind", vec![target.kind.to_owned()]),
            ("language", vec![standard]),
            (
                "public_deps",
                fields
                    .public_deps
                    .iter()
                    .map(|name| resolved.targets[name].name(name).to_owned())
                    .collect(),
            ),
            ("public_defines", fields.public_defines.clone()),
            (
                "outputs",
                outputs
                    .iter()
                    .map(|path| path_text(path))
                    .collect::<Result<_>>()?,
            ),
        ] {
            if !values.is_empty() {
                let key = format!("almond.contract.{key}");
                call(
                    lua,
                    "set_values",
                    std::iter::once(key).chain(values),
                    "    ",
                    "",
                );
            }
        }
    }
    lua.push_str("target_end()\n");
    Ok(())
}

fn render_usage(lua: &mut String, row: &CppInfo, visibility: Visibility) {
    let public = if matches!(visibility, Visibility::Public) {
        ", {public = true}"
    } else {
        ""
    };
    for (command, values) in [
        ("add_includedirs", &row.includedirs),
        ("add_linkdirs", &row.libdirs),
        ("add_links", &row.libs),
        ("add_syslinks", &row.system_libs),
        ("add_defines", &row.defines),
        ("add_cflags", &row.cflags),
        ("add_cxxflags", &row.cxxflags),
        ("add_shflags", &row.sharedlinkflags),
        ("add_ldflags", &row.exelinkflags),
    ] {
        call(
            lua,
            command,
            values.as_deref().unwrap_or_default(),
            "    ",
            public,
        );
    }
    for directory in row.bindirs.as_deref().unwrap_or_default() {
        call(lua, "add_runenvs", ["PATH", directory], "    ", public);
    }
}

fn call(
    lua: &mut String,
    function: &str,
    values: impl IntoIterator<Item = impl AsRef<str>>,
    indent: &str,
    options: &str,
) {
    let mut values = values.into_iter().peekable();
    if values.peek().is_none() {
        return;
    }
    lua.push_str(indent);
    lua.push_str(function);
    lua.push('(');
    for (index, value) in values.enumerate() {
        if index != 0 {
            lua.push_str(", ");
        }
        crate::lua_text::push_string(lua, value.as_ref());
    }
    lua.push_str(options);
    lua.push_str(")\n");
}

fn path_text(path: &Path) -> Result<String> {
    let text = OsStr::to_str(path.as_os_str())
        .ok_or_else(|| format!("Xmake Lua path is not UTF-8: {}", path.display()))?;
    Ok(if cfg!(windows) {
        text.replace('\\', "/")
    } else {
        text.to_owned()
    })
}

fn mode(mode: Mode) -> &'static str {
    match mode {
        Mode::Debug => "debug",
        Mode::Release => "release",
        Mode::ReleaseDebugInfo => "releasedbg",
    }
}

fn runtime(profile: &Profile) -> &'static str {
    match (profile.runtime, profile.mode) {
        (Some(Runtime::Static), Mode::Debug) => "MTd",
        (Some(Runtime::Static), _) => "MT",
        (_, Mode::Debug) => "MDd",
        (_, _) => "MD",
    }
}
