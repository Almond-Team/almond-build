use super::{Backend, Condition, ProjectSpec};
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum ExtensionBackend {
    Xmake,
    Bazel,
    Conan,
}

#[derive(Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
enum Stage {
    Build,
    Declare,
    Generate,
    Package,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Extension {
    pub backend: ExtensionBackend,
    pub path: String,
    pub symbol: String,
    stage: Option<Stage>,
    #[serde(default)]
    pub targets: Vec<String>,
    #[serde(default)]
    pub inputs: Vec<String>,
    #[serde(default)]
    pub outputs: Vec<String>,
    #[serde(default)]
    pub sources: Vec<String>,
    #[serde(default)]
    pub resources: Vec<String>,
    #[serde(default)]
    pub when: Condition,
}

impl Extension {
    fn stage(&self) -> Stage {
        self.stage.unwrap_or(match self.backend {
            ExtensionBackend::Xmake => Stage::Build,
            ExtensionBackend::Bazel => Stage::Declare,
            ExtensionBackend::Conan => Stage::Package,
        })
    }

    pub fn conan_generate(&self) -> bool {
        self.backend == ExtensionBackend::Conan && self.stage() == Stage::Generate
    }

    pub fn conan_package(&self) -> bool {
        self.backend == ExtensionBackend::Conan && self.stage() == Stage::Package
    }

    pub(super) fn selects(&self, backend: Backend) -> bool {
        match self.backend {
            ExtensionBackend::Conan => true,
            ExtensionBackend::Xmake => backend == Backend::Xmake,
            ExtensionBackend::Bazel => backend == Backend::Bazel,
        }
    }

    pub(super) fn validate(&self, project: &ProjectSpec) -> Result<(), String> {
        let valid_symbol = self
            .symbol
            .as_bytes()
            .first()
            .is_some_and(|byte| byte.is_ascii_alphabetic() || *byte == b'_')
            && self.symbol.bytes().all(|byte| {
                byte.is_ascii_alphanumeric()
                    || byte == b'_'
                    || self.backend == ExtensionBackend::Xmake && matches!(byte, b'.' | b'-')
            });
        if !valid_symbol {
            return Err(format!("invalid native symbol {:?}", self.symbol));
        }
        let suffix = match self.backend {
            ExtensionBackend::Xmake
                if self.stage() == Stage::Build && project.backends.contains(&Backend::Xmake) =>
            {
                ".lua"
            }
            ExtensionBackend::Bazel
                if self.stage() == Stage::Declare && project.backends.contains(&Backend::Bazel) =>
            {
                ".bzl"
            }
            ExtensionBackend::Conan if matches!(self.stage(), Stage::Generate | Stage::Package) => {
                ".py"
            }
            _ => return Err("invalid stage or disabled backend".into()),
        };
        if !self.path.ends_with(suffix) {
            return Err(format!("expected a {suffix} source file"));
        }
        for path in std::iter::once(&self.path).chain(&self.outputs) {
            crate::manifest::validate_path(path).map_err(|error| error.to_string())?;
            if path.contains(['*', '?', '[', '{']) {
                return Err(format!("expected an exact path, got {path:?}"));
            }
        }
        for path in &self.inputs {
            crate::manifest::validate_path(path).map_err(|error| error.to_string())?;
        }
        if self
            .targets
            .iter()
            .any(|target| !project.targets.contains_key(target))
            || self.targets.is_empty() && self.backend != ExtensionBackend::Conan
        {
            return Err("choose existing managed targets for the extension".into());
        }
        if self.backend == ExtensionBackend::Bazel {
            if !self.outputs.is_empty() {
                return Err("use Bazel sources and resources labels for rule outputs".into());
            }
            for label in self.sources.iter().chain(&self.resources) {
                if label
                    .strip_prefix("//")
                    .and_then(|path| path.split_once(':'))
                    .is_none_or(|(package, name)| {
                        name.is_empty()
                            || package.split('/').any(|part| matches!(part, "." | ".."))
                            || !package.bytes().chain(name.bytes()).all(|byte| {
                                byte.is_ascii_alphanumeric() || b"_./-+".contains(&byte)
                            })
                    })
                {
                    return Err(format!(
                        "expected an exact main-repository Bazel label, got {label:?}"
                    ));
                }
            }
        } else if !(self.sources.is_empty() && self.resources.is_empty()) {
            return Err("sources and resources labels apply to Bazel extensions".into());
        }
        Ok(())
    }
}
