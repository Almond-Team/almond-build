use crate::model::{Backend, Profile, ProjectSpec, Runtime};
use clap::Args;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::num::NonZeroU32;
use std::path::{Path, PathBuf};

#[derive(Args, Clone, Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct ToolPaths {
    /// Path to the Conan executable, relative to the workspace or absolute.
    #[arg(long, global = true)]
    pub conan_path: Option<PathBuf>,
    /// Path to the Xmake executable, relative to the workspace or absolute.
    #[arg(long, global = true)]
    pub xmake_path: Option<PathBuf>,
    /// Path to Bazelisk or the pinned Bazel executable, relative to the workspace or absolute.
    #[arg(long, global = true)]
    pub bazel_path: Option<PathBuf>,
    /// Path to clang-cl targeting the Windows x64 MSVC ABI.
    #[arg(long, global = true)]
    pub clang_cl_path: Option<PathBuf>,
    /// Visual Studio installation root, relative to the workspace or absolute.
    #[arg(long, global = true)]
    pub vs_root: Option<PathBuf>,
    /// Conan cache directory, relative to the workspace or absolute.
    #[arg(long, global = true)]
    pub conan_home: Option<PathBuf>,
}

#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Local {
    pub tools: ToolPaths,
    pub ide: Ide,
    pub quality: Quality,
    pub xmake: Xmake,
    pub bazel: Bazel,
    pub conan: Conan,
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct Xmake {
    pub jobs: Option<NonZeroU32>,
    pub link_jobs: Option<NonZeroU32>,
    pub verbose: Option<bool>,
    pub output_root: Option<PathBuf>,
    pub cache: XmakeCache,
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct XmakeCache {
    pub enabled: Option<bool>,
    pub directory: Option<PathBuf>,
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct Bazel {
    pub jobs: Option<NonZeroU32>,
    pub repository_cache: Option<PathBuf>,
    pub output_root: Option<PathBuf>,
    pub package_cache_root: Option<PathBuf>,
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct Conan {
    pub default_remote: Option<String>,
}

#[derive(Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct Quality {
    pub clang_format_config: Option<PathBuf>,
    pub clang_tidy_config: Option<PathBuf>,
    pub ruff_config: Option<PathBuf>,
    pub stylua_config: Option<PathBuf>,
    pub doxygen_config: Option<PathBuf>,
}

impl Quality {
    pub fn is_empty(&self) -> bool {
        self.clang_format_config.is_none()
            && self.clang_tidy_config.is_none()
            && self.ruff_config.is_none()
            && self.stylua_config.is_none()
            && self.doxygen_config.is_none()
    }
}

#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Ide {
    pub solution_dir: Option<PathBuf>,
}

pub fn read_local(text: &str) -> Result<Local, String> {
    let mut document: toml::Table = toml::from_str(text).map_err(|error| error.to_string())?;
    let tools = read_legacy_tools(document.remove("tools"), document.remove("toolchain"))?;
    let mut local: Local = toml::Value::Table(document)
        .try_into()
        .map_err(|error: toml::de::Error| error.to_string())?;
    local.tools = tools;
    Ok(local)
}

pub fn read_legacy_tools(
    tools: Option<toml::Value>,
    toolchain: Option<toml::Value>,
) -> Result<ToolPaths, String> {
    let mut flat = toml::Table::new();
    if let Some(tools) = tools {
        let rows = tools.as_table().ok_or("tools: expected a table")?;
        for (name, value) in rows {
            if let Some(properties) = value.as_table() {
                let path = properties
                    .get("path")
                    .filter(|_| properties.len() == 1)
                    .ok_or_else(|| format!("tools.{name}: expected only path"))?;
                let field = match name.as_str() {
                    "xmake" => "xmake_path",
                    "bazel" | "bazelisk" => "bazel_path",
                    "conan" => "conan_path",
                    _ => return Err(format!("tools.{name}.path is not supported")),
                };
                if flat.insert(field.into(), path.clone()).is_some() {
                    return Err(format!("tools.{name}.path conflicts with {field}"));
                }
            } else if flat.insert(name.clone(), value.clone()).is_some() {
                return Err(format!("tools.{name}: duplicate setting"));
            }
        }
    }
    if let Some(toolchain) = toolchain {
        for (name, value) in toolchain.as_table().ok_or("toolchain: expected a table")? {
            let field = match name.as_str() {
                "vs_root" => "vs_root",
                "clang_cl" => "clang_cl_path",
                _ => return Err(format!("toolchain.{name} is not supported")),
            };
            if flat.insert(field.into(), value.clone()).is_some() {
                return Err(format!("toolchain.{name} conflicts with tools.{field}"));
            }
        }
    }
    let paths: ToolPaths = toml::Value::Table(flat)
        .try_into()
        .map_err(|error: toml::de::Error| error.to_string())?;
    if paths.arguments().any(|(_, path)| {
        path.as_os_str().is_empty()
            || path
                .to_str()
                .is_some_and(|text| text.contains(['\n', '\r', '\0']))
    }) {
        return Err("tools: expected nonempty single-line paths".into());
    }
    Ok(paths)
}

#[derive(Default)]
pub struct Settings {
    pub project: ToolPaths,
    pub quality: Quality,
    pub xmake: Xmake,
    pub bazel: Bazel,
    pub conan: Conan,
    pub remote_override: Option<String>,
    pub local: Local,
    pub cli: ToolPaths,
}

#[derive(Clone, Copy)]
pub enum Tool {
    Conan,
    Xmake,
    Bazel,
    ClangCl,
    VisualStudio,
    ConanHome,
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "kebab-case")]
enum Source {
    Cli,
    Local,
    Project,
    Environment,
    Default,
}

#[derive(Serialize)]
pub struct Setting {
    pub value: PathBuf,
    source: Source,
    environment: Option<&'static str>,
}

impl Setting {
    pub fn from_environment(name: &'static str, default: &'static str) -> Self {
        std::env::var_os(name).map_or_else(
            || Self {
                value: default.into(),
                source: Source::Default,
                environment: None,
            },
            |value| Self {
                value: value.into(),
                source: Source::Environment,
                environment: Some(name),
            },
        )
    }

    pub fn is_default(&self) -> bool {
        matches!(self.source, Source::Default)
    }
}

impl ToolPaths {
    pub fn arguments(&self) -> impl Iterator<Item = (&'static str, &Path)> {
        [
            ("--conan-path", Tool::Conan),
            ("--xmake-path", Tool::Xmake),
            ("--bazel-path", Tool::Bazel),
            ("--clang-cl-path", Tool::ClangCl),
            ("--vs-root", Tool::VisualStudio),
            ("--conan-home", Tool::ConanHome),
        ]
        .into_iter()
        .filter_map(|(flag, tool)| self.for_tool(tool).map(|path| (flag, path)))
    }

    fn for_tool(&self, tool: Tool) -> Option<&Path> {
        match tool {
            Tool::Conan => &self.conan_path,
            Tool::Xmake => &self.xmake_path,
            Tool::Bazel => &self.bazel_path,
            Tool::ClangCl => &self.clang_cl_path,
            Tool::VisualStudio => &self.vs_root,
            Tool::ConanHome => &self.conan_home,
        }
        .as_deref()
    }

    pub fn fallback(&self, stored: Self) -> Self {
        Self {
            conan_path: self.conan_path.clone().or(stored.conan_path),
            xmake_path: self.xmake_path.clone().or(stored.xmake_path),
            bazel_path: self.bazel_path.clone().or(stored.bazel_path),
            clang_cl_path: self.clang_cl_path.clone().or(stored.clang_cl_path),
            vs_root: self.vs_root.clone().or(stored.vs_root),
            conan_home: self.conan_home.clone().or(stored.conan_home),
        }
    }
}

impl Tool {
    pub fn environment(self) -> &'static str {
        match self {
            Self::Conan => "ALMOND_CONAN_PATH",
            Self::Xmake => "ALMOND_XMAKE_PATH",
            Self::Bazel => "ALMOND_BAZEL_PATH",
            Self::ClangCl => "ALMOND_CLANG_CL_PATH",
            Self::VisualStudio => "ALMOND_VS_ROOT",
            Self::ConanHome => "CONAN_HOME",
        }
    }

    fn default_value(self, root: &Path) -> Option<PathBuf> {
        match self {
            Self::Conan => Some("conan".into()),
            Self::Xmake => Some(
                crate::environment::cached_builder(root, "xmake").unwrap_or_else(|| "xmake".into()),
            ),
            Self::Bazel => Some(
                crate::environment::cached_builder(root, "bazel")
                    .unwrap_or_else(|| "bazelisk".into()),
            ),
            Self::ClangCl => Some("clang-cl".into()),
            Self::VisualStudio => None,
            Self::ConanHome => Some(root.join("build/conan-home")),
        }
    }
}

impl Settings {
    pub fn xmake(&self) -> Xmake {
        let local = &self.local.xmake;
        let project = &self.xmake;
        Xmake {
            jobs: local.jobs.or(project.jobs),
            link_jobs: local.link_jobs.or(project.link_jobs),
            verbose: local.verbose.or(project.verbose),
            output_root: local
                .output_root
                .clone()
                .or_else(|| project.output_root.clone()),
            cache: XmakeCache {
                enabled: local.cache.enabled.or(project.cache.enabled),
                directory: local
                    .cache
                    .directory
                    .clone()
                    .or_else(|| project.cache.directory.clone()),
            },
        }
    }

    pub fn bazel(&self) -> Bazel {
        let local = &self.local.bazel;
        let project = &self.bazel;
        Bazel {
            jobs: local.jobs.or(project.jobs),
            repository_cache: local
                .repository_cache
                .clone()
                .or_else(|| project.repository_cache.clone()),
            output_root: local
                .output_root
                .clone()
                .or_else(|| project.output_root.clone()),
            package_cache_root: local
                .package_cache_root
                .clone()
                .or_else(|| project.package_cache_root.clone()),
        }
    }

    pub fn conan_remote(&self) -> Result<Option<&str>, String> {
        let selected = self
            .remote_override
            .as_deref()
            .or(self.local.conan.default_remote.as_deref())
            .or(self.conan.default_remote.as_deref());
        if selected.is_some_and(|name| {
            name.is_empty() || name.chars().any(|c| c.is_whitespace() || c.is_control())
        }) {
            return Err("conan.default_remote expects a nonempty remote name".into());
        }
        Ok(selected)
    }

    pub fn tool(&self, tool: Tool, root: &Path) -> Option<Setting> {
        let environment = tool.environment();
        let selected = [
            (Source::Cli, &self.cli),
            (Source::Local, &self.local.tools),
            (Source::Project, &self.project),
        ]
        .into_iter()
        .find_map(|(source, paths)| {
            paths.for_tool(tool).map(|path| Setting {
                value: root.join(path),
                source,
                environment: None,
            })
        });
        selected.or_else(|| {
            if let Some(value) = std::env::var_os(environment) {
                let path = PathBuf::from(value);
                let directory = matches!(tool, Tool::ConanHome | Tool::VisualStudio);
                return Some(Setting {
                    value: if directory { root.join(&path) } else { path },
                    source: Source::Environment,
                    environment: Some(environment),
                });
            }
            Some(Setting {
                value: tool.default_value(root)?,
                source: Source::Default,
                environment: None,
            })
        })
    }
}

#[derive(Serialize)]
pub struct Explanation<'a> {
    profile: &'a str,
    backend: Backend,
    configuration: &'a Profile,
    tools: BTreeMap<&'static str, Option<Setting>>,
    tool_settings: BTreeMap<&'static str, serde_json::Value>,
    solution_directory: Setting,
    runtime: RuntimeSelection,
    launch_environment_names: BTreeMap<&'a str, Vec<&'a str>>,
    manifest_inputs: &'a std::collections::BTreeSet<PathBuf>,
    environment_inputs: &'a std::collections::BTreeSet<String>,
}

#[derive(Serialize)]
struct RuntimeSelection {
    value: Runtime,
    source: Source,
}

pub fn explain<'a>(
    root: &Path,
    project: &'a ProjectSpec,
    profile: Option<&str>,
    backend: Option<Backend>,
) -> Result<Explanation<'a>, String> {
    let (profile, configuration) = project.profile(profile)?;
    let backend = backend.unwrap_or(project.backend);
    if !project.backends.contains(&backend) {
        return Err("the requested backend is not enabled for this workspace".into());
    }
    let tools = [
        ("conan_path", Tool::Conan),
        ("xmake_path", Tool::Xmake),
        ("bazel_path", Tool::Bazel),
        ("clang_cl_path", Tool::ClangCl),
        ("vs_root", Tool::VisualStudio),
        ("conan_home", Tool::ConanHome),
    ]
    .into_iter()
    .map(|(name, tool)| (name, project.settings.tool(tool, root)))
    .collect();
    let directory = project.settings.local.ide.solution_dir.as_deref();
    let (source, solution) = if let Some(path) = directory {
        (Source::Local, path)
    } else if let Some(path) = project.solution_directory.as_deref() {
        (Source::Project, Path::new(path))
    } else {
        let path = match backend {
            Backend::Xmake => "build/rider/xmake/almond",
            Backend::Bazel => "build/rider/bazel/almond",
        };
        (Source::Default, Path::new(path))
    };
    Ok(Explanation {
        profile,
        backend,
        configuration,
        tools,
        tool_settings: explain_tools(root, &project.settings),
        solution_directory: Setting {
            value: root.join(solution),
            source,
            environment: None,
        },
        runtime: RuntimeSelection {
            value: configuration.runtime.unwrap_or(Runtime::Dynamic),
            source: if configuration.runtime.is_some() {
                Source::Project
            } else {
                Source::Default
            },
        },
        launch_environment_names: project
            .launches
            .iter()
            .map(|(name, launch)| {
                (
                    name.as_str(),
                    launch.environment.keys().map(String::as_str).collect(),
                )
            })
            .collect(),
        manifest_inputs: &project.manifest_inputs,
        environment_inputs: &project.environment_inputs,
    })
}

fn explain_tools(root: &Path, settings: &Settings) -> BTreeMap<&'static str, serde_json::Value> {
    let local = &settings.local;
    let mut result = BTreeMap::new();
    let mut add = |name, choice| {
        result.insert(name, choice);
    };
    add(
        "conan.default_remote",
        chosen(
            local.conan.default_remote.as_deref(),
            settings.conan.default_remote.as_deref(),
        ),
    );
    add("xmake.jobs", chosen(local.xmake.jobs, settings.xmake.jobs));
    add(
        "xmake.link_jobs",
        chosen(local.xmake.link_jobs, settings.xmake.link_jobs),
    );
    add(
        "xmake.verbose",
        chosen(local.xmake.verbose, settings.xmake.verbose),
    );
    add(
        "xmake.cache.enabled",
        chosen(local.xmake.cache.enabled, settings.xmake.cache.enabled),
    );
    add(
        "xmake.cache.directory",
        chosen(
            local
                .xmake
                .cache
                .directory
                .as_ref()
                .map(|path| root.join(path)),
            settings
                .xmake
                .cache
                .directory
                .as_ref()
                .map(|path| root.join(path)),
        ),
    );
    add(
        "xmake.output_root",
        chosen(
            local.xmake.output_root.as_ref().map(|path| root.join(path)),
            settings
                .xmake
                .output_root
                .as_ref()
                .map(|path| root.join(path)),
        ),
    );
    add("bazel.jobs", chosen(local.bazel.jobs, settings.bazel.jobs));
    add(
        "bazel.repository_cache",
        chosen(
            local
                .bazel
                .repository_cache
                .as_ref()
                .map(|path| root.join(path)),
            settings
                .bazel
                .repository_cache
                .as_ref()
                .map(|path| root.join(path)),
        ),
    );
    for (name, local, project, variable) in [
        (
            "bazel.output_root",
            local.bazel.output_root.as_ref(),
            settings.bazel.output_root.as_ref(),
            "ALMOND_BAZEL_OUTPUT_ROOT",
        ),
        (
            "bazel.package_cache_root",
            local.bazel.package_cache_root.as_ref(),
            settings.bazel.package_cache_root.as_ref(),
            "ALMOND_BAZEL_PACKAGE_CACHE",
        ),
    ] {
        let selected = if let Some(value) =
            std::env::var_os(variable).filter(|_| local.is_none() && project.is_none())
        {
            serde_json::json!({"value": root.join(value), "source": Source::Environment, "environment": variable})
        } else {
            chosen(
                local.map(|path| root.join(path)),
                project.map(|path| root.join(path)),
            )
        };
        add(name, selected);
    }
    result
}

fn chosen<T: Serialize>(local: Option<T>, project: Option<T>) -> serde_json::Value {
    let source = if local.is_some() {
        Source::Local
    } else if project.is_some() {
        Source::Project
    } else {
        Source::Default
    };
    serde_json::json!({"value": local.or(project), "source": source})
}
