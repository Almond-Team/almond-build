use super::Result;
use crate::model::{OptionValue, ResolvedProject};
use serde::Serialize;
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Serialize)]
pub(super) struct Generate<'a> {
    source: &'a Path,
    profile: &'a str,
    options: &'a BTreeMap<String, OptionValue>,
    hooks: BTreeMap<&'a str, Hook<'a>>,
}

#[derive(Serialize)]
struct Hook<'a> {
    file: PathBuf,
    inputs: Vec<PathBuf>,
    outputs: &'a [String],
    targets: &'a [String],
    symbol: &'a str,
    inputs_digest: String,
}

impl<'a> Generate<'a> {
    pub fn new(source: &'a Path, resolved: &'a ResolvedProject<'_>) -> Result<Self> {
        Self::select(source, resolved, crate::model::Extension::conan_generate)
    }

    pub(super) fn for_package(source: &'a Path, resolved: &'a ResolvedProject<'_>) -> Result<Self> {
        Self::select(source, resolved, crate::model::Extension::conan_package)
    }

    fn select(
        source: &'a Path,
        resolved: &'a ResolvedProject<'_>,
        selected: impl Fn(&crate::model::Extension) -> bool,
    ) -> Result<Self> {
        let hooks = resolved
            .extensions
            .iter()
            .filter(|(_, hook)| selected(hook))
            .map(|(name, hook)| {
                let (file, inputs) = crate::project_files::extension_paths(source, hook)?;
                let mut digest = blake3::Hasher::new();
                for path in std::iter::once(&file).chain(&inputs) {
                    digest.update(blake3::hash(&fs::read(path)?).as_bytes());
                }
                Ok((
                    name.as_str(),
                    Hook {
                        file,
                        inputs,
                        outputs: &hook.outputs,
                        targets: &hook.targets,
                        symbol: &hook.symbol,
                        inputs_digest: digest.finalize().to_hex().to_string(),
                    },
                ))
            })
            .collect::<Result<_>>()?;
        Ok(Self {
            source,
            profile: resolved.profile,
            options: &resolved.options,
            hooks,
        })
    }

    pub fn is_empty(&self) -> bool {
        self.hooks.is_empty()
    }

    pub fn render(&self, resolved: &ResolvedProject<'_>) -> Result<String> {
        let host = resolved
            .dependencies
            .host
            .iter()
            .map(|row| row.reference.as_str())
            .collect::<Vec<_>>();
        let build = resolved
            .dependencies
            .build
            .iter()
            .map(|row| row.reference.as_str())
            .collect::<Vec<_>>();
        let mut recipe = String::new();
        for (name, data) in [
            ("HOST", serde_json::to_string(&host)?),
            ("BUILD", serde_json::to_string(&build)?),
            ("GENERATE", serde_json::to_string(self)?),
        ] {
            recipe.push_str(&format!(
                "{name} = json.loads({})\n",
                serde_json::to_string(&data)?
            ));
        }
        Ok(include_str!("generate.py.in")
            .replace("# RUST_HOOK", include_str!("hook.py.in"))
            .replace("# RUST_CONTEXT", &recipe))
    }

    pub fn collect(
        &self,
        output: &Path,
        stage: &Path,
        generated: &mut BTreeMap<PathBuf, Vec<u8>>,
    ) -> Result<()> {
        let root = output.join("extensions");
        for (name, hook) in &self.hooks {
            let local = dunce::canonicalize(root.join(name))?;
            if !local.starts_with(output) {
                return Err(format!("Conan hook {name:?} escaped its output directory").into());
            }
            for file in hook.outputs {
                let path = dunce::canonicalize(local.join(file))?;
                if !path.starts_with(&local) || !path.is_file() {
                    return Err(
                        format!("Conan hook {name:?} has an invalid output {file:?}").into(),
                    );
                }
                generated.insert(
                    stage.join("conan-extensions").join(name).join(file),
                    fs::read(path)?,
                );
            }
        }
        Ok(())
    }
}
