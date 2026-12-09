use crate::settings::Settings;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::path::PathBuf;

mod extensions;
mod resolution;
pub use extensions::{Extension, ExtensionBackend};
pub use resolution::ResolvedProject;

#[derive(Clone, Copy, Default, Deserialize, Eq, PartialEq, Serialize, clap::ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum Backend {
    #[default]
    Xmake,
    Bazel,
}

#[derive(Clone, Copy, Default, Deserialize, Serialize, clap::ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum Compiler {
    #[default]
    Msvc,
    ClangCl,
}

#[derive(Clone, Copy, Deserialize, Serialize, clap::ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum Mode {
    Debug,
    Release,
    #[serde(alias = "profile")]
    ReleaseDebugInfo,
}

impl Mode {
    pub fn from_name(name: &str) -> Option<Self> {
        match name {
            "debug" => Some(Self::Debug),
            "release" => Some(Self::Release),
            "release-debug-info" => Some(Self::ReleaseDebugInfo),
            _ => None,
        }
    }
}

#[derive(Clone, Copy, Deserialize, Serialize, clap::ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum Runtime {
    Dynamic,
    Static,
}

#[derive(Default)]
pub struct ProfileSpec {
    pub compiler: Compiler,
    pub cppstd: Option<u16>,
    pub mode: Option<Mode>,
    pub runtime: Option<Runtime>,
    pub options: ProfileOptions,
}

#[derive(Clone, Serialize)]
pub struct Profile {
    pub compiler: Compiler,
    pub cppstd: u16,
    pub mode: Mode,
    pub runtime: Option<Runtime>,
    #[serde(flatten)]
    pub options: ProfileOptions,
}

#[derive(Clone, Copy, Default, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Platform {
    #[default]
    Windows,
    Linux,
    Macos,
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct ProfileOptions {
    pub platform: Platform,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub arch: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ide_name: Option<String>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub options: BTreeMap<String, OptionValue>,
}

#[derive(Clone, PartialEq, Eq, Debug, Deserialize, Serialize)]
#[serde(untagged)]
pub enum OptionValue {
    Bool(bool),
    Text(String),
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(untagged)]
pub enum OptionDefinition {
    Bool(bool),
    Text {
        default: String,
        values: Vec<String>,
    },
}

impl OptionDefinition {
    pub fn default_value(&self) -> OptionValue {
        match self {
            Self::Bool(value) => OptionValue::Bool(*value),
            Self::Text { default, .. } => OptionValue::Text(default.clone()),
        }
    }

    fn contains(&self, value: &OptionValue) -> bool {
        match (self, value) {
            (Self::Bool(_), OptionValue::Bool(_)) => true,
            (Self::Text { values, .. }, OptionValue::Text(value)) => values.contains(value),
            _ => false,
        }
    }
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct Condition {
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub platforms: Vec<Platform>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub profiles: Vec<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub backends: Vec<Backend>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub options: BTreeMap<String, OptionValue>,
}

#[derive(Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum TargetKind {
    HeaderOnly,
    Static,
    Shared,
    Library,
    Executable,
    Test,
    Benchmark,
}

impl TargetKind {
    pub fn executable(self) -> bool {
        matches!(self, Self::Executable | Self::Test | Self::Benchmark)
    }
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct Target {
    pub kind: Option<TargetKind>,
    #[serde(flatten)]
    pub fields: TargetFields,
    pub ide_group: Option<String>,
    pub ide_build: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    #[serde(skip_serializing_if = "String::is_empty")]
    pub bazel_package: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub shared_if: Option<String>,
    pub when: Condition,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub variants: Vec<TargetVariant>,
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct TargetFields {
    pub sources: Vec<String>,
    pub exclude_sources: Vec<String>,
    pub headers: Vec<String>,
    pub public_includes: Vec<String>,
    pub private_includes: Vec<String>,
    pub external_includes: Vec<String>,
    pub library_dirs: Vec<String>,
    pub resources: Vec<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub winresources: Vec<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub natvis: Vec<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub generated: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pch: Option<PrecompiledHeader>,
    pub public_defines: Vec<String>,
    pub private_defines: Vec<String>,
    pub deps: Vec<String>,
    pub public_deps: Vec<String>,
    pub syslinks: Vec<String>,
    pub cflags: Vec<String>,
    pub cxxflags: Vec<String>,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct PrecompiledHeader {
    pub header: String,
    #[serde(default)]
    pub exclude: Vec<String>,
}

#[derive(Clone, Deserialize, Serialize)]
pub struct TargetVariant {
    pub when: Condition,
    #[serde(flatten)]
    pub fields: TargetFields,
}

#[derive(Clone, Default, Serialize)]
pub struct Launch {
    pub target: String,
    pub directory: Option<String>,
    pub arguments: Vec<String>,
    pub environment: BTreeMap<String, String>,
}

#[derive(Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct IdeProjectOptions {
    pub build: bool,
    pub group: Option<String>,
}

#[derive(Serialize)]
pub struct IdeProject {
    pub path: String,
    pub options: IdeProjectOptions,
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum Visibility {
    Private,
    Public,
}

#[derive(Clone, Serialize)]
pub struct Binding {
    pub target: String,
    pub component: String,
    pub visibility: Visibility,
}

#[derive(Clone, Serialize)]
pub struct Requirement {
    pub reference: String,
    pub bindings: Vec<Binding>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub options: BTreeMap<String, String>,
    pub when: Condition,
}

#[derive(Clone, Default, Serialize)]
pub struct Dependencies {
    pub host: Vec<Requirement>,
    pub build: Vec<Requirement>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub options: BTreeMap<String, String>,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Package {
    pub version: String,
    pub backend: Option<Backend>,
    pub main_target: String,
    pub components: Vec<String>,
}

#[derive(Serialize)]
pub struct ProjectSpec {
    pub name: String,
    pub backend: Backend,
    pub backends: Vec<Backend>,
    pub cppstd: u16,
    pub native: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub native_kind: Option<String>,
    pub default_profile: String,
    pub profiles: BTreeMap<String, Profile>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub options: BTreeMap<String, OptionDefinition>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub package: Option<Package>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub bazel_modules: BTreeMap<String, String>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub extensions: BTreeMap<String, Extension>,
    pub targets: BTreeMap<String, Target>,
    pub dependencies: Dependencies,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub dependency_file: Option<PathBuf>,
    pub solution_items: BTreeSet<String>,
    pub solution_directory: Option<String>,
    pub launches: BTreeMap<String, Launch>,
    pub ide_projects: BTreeMap<String, IdeProject>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub project_guids: BTreeMap<String, String>,
    pub manifest_inputs: BTreeSet<PathBuf>,
    pub environment_inputs: BTreeSet<String>,
    #[serde(skip)]
    pub settings: Settings,
    #[serde(skip)]
    pub cli_options: BTreeMap<String, OptionValue>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub legacy: Option<LegacyManifest>,
}

#[derive(Serialize)]
pub struct LegacyManifest {
    pub schema: Option<u16>,
    pub package_version: Option<String>,
    pub main_target: Option<String>,
    pub managed_requirements: bool,
    pub target_names: BTreeMap<String, String>,
}

impl ProjectSpec {
    pub fn profile(&self, name: Option<&str>) -> Result<(&str, &Profile), String> {
        let name = name.unwrap_or(&self.default_profile);
        self.profiles
            .get_key_value(name)
            .map(|(name, profile)| (name.as_str(), profile))
            .ok_or_else(|| format!("unknown profile {name:?}"))
    }

    pub fn validate_targets(&self) -> Result<(), String> {
        for (name, target) in &self.targets {
            if target.kind.is_none() {
                return Err(format!("target {name:?} needs a kind"));
            }
            for dependency in target
                .fields
                .deps
                .iter()
                .chain(&target.fields.public_deps)
                .chain(target.variants.iter().flat_map(|variant| {
                    variant
                        .fields
                        .deps
                        .iter()
                        .chain(&variant.fields.public_deps)
                }))
            {
                if !self.targets.contains_key(dependency) {
                    return Err(format!(
                        "target {name:?} depends on unknown target {dependency:?}"
                    ));
                }
            }
        }
        for requirement in &self.dependencies.host {
            for binding in &requirement.bindings {
                if !self.native && !self.targets.contains_key(&binding.target) {
                    return Err(format!(
                        "{} binds unknown target {:?}",
                        requirement.reference, binding.target
                    ));
                }
            }
        }
        for (name, launch) in &self.launches {
            if launch.target.is_empty()
                || !self.native
                    && self
                        .targets
                        .get(&launch.target)
                        .is_none_or(|target| !target.kind.is_some_and(TargetKind::executable))
            {
                return Err(format!("launch {name:?} needs an executable target"));
            }
        }
        self.validate_configuration()
    }
}
