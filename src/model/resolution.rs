use super::{
    Backend, Condition, Dependencies, Extension, OptionValue, Platform, Profile, ProjectSpec,
    Target, TargetFields, TargetKind,
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Serialize)]
pub struct ResolvedProject<'a> {
    pub profile: &'a str,
    pub configuration: &'a Profile,
    pub backend: Backend,
    pub options: BTreeMap<String, OptionValue>,
    pub targets: BTreeMap<String, Target>,
    pub dependencies: Dependencies,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub bazel_modules: &'a BTreeMap<String, String>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub extensions: BTreeMap<String, Extension>,
}

impl ResolvedProject<'_> {
    pub fn runtime_dependencies<'a>(&'a self, target: &'a Target) -> Vec<&'a str> {
        let mut visited = BTreeSet::new();
        let mut runtime = Vec::new();
        let mut pending = target.fields.edges().collect::<Vec<_>>();
        pending.reverse();
        while let Some(edge) = pending.pop() {
            if !visited.insert(edge) {
                continue;
            }
            let dependency = &self.targets[edge];
            if dependency.kind == Some(TargetKind::Shared) {
                runtime.push(edge.as_str());
            }
            let direct = dependency.fields.edges().collect::<Vec<_>>();
            pending.extend(direct.into_iter().rev());
        }
        runtime
    }
}

impl ProjectSpec {
    pub fn parse_options(
        &self,
        arguments: &[String],
    ) -> Result<BTreeMap<String, OptionValue>, String> {
        let mut overrides = BTreeMap::new();
        for argument in arguments {
            let (name, value) = argument
                .split_once('=')
                .ok_or("expected --option NAME=VALUE")?;
            let value = match self.options.get(name) {
                Some(super::OptionDefinition::Bool(_)) => OptionValue::Bool(
                    value
                        .parse()
                        .map_err(|_| format!("option {name:?} expects true or false"))?,
                ),
                Some(super::OptionDefinition::Text { .. }) => OptionValue::Text(value.to_owned()),
                None => return Err(format!("unknown option {name:?}")),
            };
            self.check_option_value(name, &value)?;
            if overrides.insert(name.to_owned(), value).is_some() {
                return Err(format!("option {name:?} supplied more than once"));
            }
        }
        Ok(overrides)
    }

    pub fn resolve(
        &self,
        profile: Option<&str>,
        backend: Backend,
        overrides: &BTreeMap<String, OptionValue>,
    ) -> Result<ResolvedProject<'_>, String> {
        self.resolve_values(profile, backend, self.cli_options.iter().chain(overrides))
    }

    pub fn resolve_default(
        &self,
        profile: Option<&str>,
        backend: Backend,
    ) -> Result<ResolvedProject<'_>, String> {
        self.resolve_values(profile, backend, std::iter::empty())
    }

    fn resolve_values<'b>(
        &self,
        profile: Option<&str>,
        backend: Backend,
        overrides: impl Iterator<Item = (&'b String, &'b OptionValue)>,
    ) -> Result<ResolvedProject<'_>, String> {
        let (profile, configuration) = self.profile(profile)?;
        if !self.backends.contains(&backend) {
            return Err("the requested backend is not enabled for this workspace".into());
        }
        let mut options = self
            .options
            .iter()
            .map(|(name, option)| (name.clone(), option.default_value()))
            .collect::<BTreeMap<_, _>>();
        let mut apply = |name: &String, value: &OptionValue| -> Result<(), String> {
            self.check_option_value(name, value)?;
            options.insert(name.clone(), value.clone());
            Ok(())
        };
        for (name, value) in &configuration.options.options {
            apply(name, value)?;
        }
        for (name, value) in overrides {
            apply(name, value)?;
        }
        let accepts = |when: &Condition| {
            (when.platforms.is_empty() || when.platforms.contains(&configuration.options.platform))
                && (when.profiles.is_empty() || when.profiles.iter().any(|name| name == profile))
                && (when.backends.is_empty() || when.backends.contains(&backend))
                && when
                    .options
                    .iter()
                    .all(|(name, value)| options.get(name) == Some(value))
        };
        let mut targets = BTreeMap::new();
        for (name, target) in &self.targets {
            if !accepts(&target.when) {
                continue;
            }
            let mut effective = target.clone();
            for variant in target.variants.iter().filter(|row| accepts(&row.when)) {
                effective.fields.extend(&variant.fields);
            }
            if effective.kind == Some(TargetKind::Library) {
                let shared = effective
                    .shared_if
                    .as_ref()
                    .and_then(|option| options.get(option));
                effective.kind = Some(if shared == Some(&OptionValue::Bool(true)) {
                    TargetKind::Shared
                } else {
                    TargetKind::Static
                });
            }
            effective.when = Condition::default();
            effective.variants.clear();
            targets.insert(name.clone(), effective);
        }
        if let Some(package) = &self.package
            && !targets.contains_key(&package.main_target)
        {
            return Err(format!(
                "package.main_target {:?} is disabled for profile {profile}",
                package.main_target
            ));
        }
        for (name, target) in &targets {
            for dependency in target.fields.edges() {
                if !targets.contains_key(dependency) {
                    return Err(format!(
                        "target {name:?} depends on {dependency:?}, disabled for profile {profile}"
                    ));
                }
            }
        }
        validate_order(&targets, backend, profile)?;
        let dependencies = Dependencies {
            host: self
                .dependencies
                .host
                .iter()
                .filter(|item| accepts(&item.when))
                .cloned()
                .collect(),
            build: self
                .dependencies
                .build
                .iter()
                .filter(|item| accepts(&item.when))
                .cloned()
                .collect(),
            options: self.dependencies.options.clone(),
        };
        let extensions = self
            .extensions
            .iter()
            .filter_map(|(id, extension)| {
                if !extension.selects(backend) || !accepts(&extension.when) {
                    return None;
                }
                let mut active = extension.clone();
                active.targets.retain(|name| targets.contains_key(name));
                (extension.targets.is_empty() || !active.targets.is_empty())
                    .then(|| (id.clone(), active))
            })
            .collect();
        Ok(ResolvedProject {
            profile,
            configuration,
            backend,
            options,
            targets,
            dependencies,
            bazel_modules: &self.bazel_modules,
            extensions,
        })
    }

    fn check_option_value(&self, name: &str, value: &OptionValue) -> Result<(), String> {
        match self.options.get(name) {
            Some(values) if values.contains(value) => Ok(()),
            Some(_) => Err(format!("option {name:?} cannot take {value:?}")),
            None => Err(format!("unknown option {name:?}")),
        }
    }

    pub(super) fn validate_configuration(&self) -> Result<(), String> {
        for (name, definition) in &self.options {
            self.check_option_value(name, &definition.default_value())?;
        }
        let mut profile_ids = BTreeSet::new();
        let mut labels = BTreeSet::new();
        for (name, profile) in &self.profiles {
            if !profile_ids.insert(name.to_ascii_lowercase()) {
                return Err(format!("duplicate Windows profile name {name:?}"));
            }
            let label = profile.options.ide_name.as_deref().unwrap_or(name);
            if label.is_empty()
                || label.trim() != label
                || label
                    .chars()
                    .any(|b| b.is_control() || matches!(b, '#' | '|' | '"' | '\'' | '=' | ';'))
                || !labels.insert(label.to_ascii_lowercase())
            {
                return Err(format!(
                    "profiles.{name}.ide_name: invalid or duplicate solution configuration {label:?}"
                ));
            }
        }
        if !self.backends.contains(&self.backend) {
            return Err("the default backend must be enabled for this workspace".into());
        }
        if !self.bazel_modules.is_empty()
            && (self.native || !self.backends.contains(&Backend::Bazel))
        {
            return Err("bazelmodules belongs to managed workspaces with Bazel enabled".into());
        }
        for (name, version) in &self.bazel_modules {
            if matches!(
                name.as_str(),
                "rules_cc" | "platforms" | "bazel_tools" | "local_config_cc" | "almond_config"
            ) {
                return Err(format!(
                    "bazelmodules.{name} collides with the managed toolchain"
                ));
            }
            if !name.as_bytes().first().is_some_and(u8::is_ascii_lowercase)
                || !name.bytes().all(|byte| {
                    byte.is_ascii_lowercase()
                        || byte.is_ascii_digit()
                        || matches!(byte, b'-' | b'_' | b'.')
                })
                || version.is_empty()
                || version.contains(char::is_whitespace)
                || version.contains(char::is_control)
            {
                return Err(format!(
                    "bazelmodules.{name}: expected a Bazel module name and version"
                ));
            }
        }
        if let Some(package) = &self.package {
            if !package.components.contains(&package.main_target)
                || package
                    .components
                    .iter()
                    .any(|name| !self.targets.contains_key(name))
            {
                return Err(
                    "package.components must be declared targets and include package.main_target"
                        .into(),
                );
            }
            if package
                .backend
                .is_some_and(|backend| !self.backends.contains(&backend))
            {
                return Err("package.backend must be enabled for the workspace".into());
            }
        }
        for (name, extension) in &self.extensions {
            extension
                .validate(self)
                .map_err(|error| format!("extensions.{name}: {error}"))?;
        }
        for (name, rows) in &self.targets {
            if let Some(option) = &rows.shared_if
                && (rows.kind != Some(TargetKind::Library)
                    || !matches!(
                        self.options.get(option),
                        Some(super::OptionDefinition::Bool(_))
                    ))
            {
                return Err(format!(
                    "target {name:?}: shared_if requires a library and a boolean option"
                ));
            }
            if let Some(alias) = &rows.name {
                crate::manifest::identifier(alias).map_err(|error| error.to_string())?;
            }
            for fields in
                std::iter::once(&rows.fields).chain(rows.variants.iter().map(|row| &row.fields))
            {
                crate::manifest::validate_target_fields(fields)
                    .map_err(|error| format!("targets.{name}: {error}"))?;
            }
        }
        for condition in self
            .targets
            .values()
            .flat_map(|target| {
                std::iter::once(&target.when)
                    .chain(target.variants.iter().map(|variant| &variant.when))
            })
            .chain(
                self.dependencies
                    .host
                    .iter()
                    .chain(&self.dependencies.build)
                    .map(|row| &row.when),
            )
            .chain(self.extensions.values().map(|extension| &extension.when))
        {
            for (name, value) in &condition.options {
                self.check_option_value(name, value)?;
            }
            for name in &condition.profiles {
                self.profile(Some(name))?;
            }
            if condition
                .backends
                .iter()
                .any(|backend| !self.backends.contains(backend))
            {
                return Err("a condition refers to a disabled backend".into());
            }
        }
        if self
            .dependencies
            .host
            .iter()
            .chain(&self.dependencies.build)
            .any(|row| !row.when.backends.is_empty())
        {
            return Err("Conan requirements must share a resolution across backends".into());
        }
        for profile in self.profiles.keys() {
            for &backend in &self.backends {
                self.resolve_default(Some(profile), backend)?;
            }
        }
        Ok(())
    }
}

impl Target {
    pub fn name<'a>(&'a self, key: &'a str) -> &'a str {
        self.name.as_deref().unwrap_or(key)
    }
}

impl Profile {
    pub fn windows_x64(&self) -> Result<(), String> {
        if self.options.platform == Platform::Windows
            && self
                .options
                .arch
                .as_deref()
                .is_none_or(|arch| arch == "x86_64")
        {
            Ok(())
        } else {
            Err("this build route supports Windows x64 with MSVC or clang-cl".into())
        }
    }
}

impl TargetFields {
    pub fn edges(&self) -> impl Iterator<Item = &String> {
        self.deps.iter().chain(&self.public_deps)
    }

    fn extend(&mut self, other: &Self) {
        for (destination, source) in [
            (&mut self.sources, &other.sources),
            (&mut self.exclude_sources, &other.exclude_sources),
            (&mut self.headers, &other.headers),
            (&mut self.public_includes, &other.public_includes),
            (&mut self.private_includes, &other.private_includes),
            (&mut self.external_includes, &other.external_includes),
            (&mut self.library_dirs, &other.library_dirs),
            (&mut self.resources, &other.resources),
            (&mut self.winresources, &other.winresources),
            (&mut self.natvis, &other.natvis),
            (&mut self.generated, &other.generated),
            (&mut self.public_defines, &other.public_defines),
            (&mut self.private_defines, &other.private_defines),
            (&mut self.deps, &other.deps),
            (&mut self.public_deps, &other.public_deps),
            (&mut self.syslinks, &other.syslinks),
            (&mut self.cflags, &other.cflags),
            (&mut self.cxxflags, &other.cxxflags),
        ] {
            for item in source {
                if !destination.contains(item) {
                    destination.push(item.clone());
                }
            }
        }
        if other.pch.is_some() {
            self.pch.clone_from(&other.pch);
        }
    }
}

fn validate_order(
    targets: &BTreeMap<String, Target>,
    backend: Backend,
    profile: &str,
) -> Result<(), String> {
    let mut names = BTreeSet::new();
    let mut incoming = BTreeMap::new();
    let mut users = BTreeMap::<&str, Vec<&str>>::new();
    for (name, target) in targets {
        let package = if backend == Backend::Xmake {
            ""
        } else {
            target.bazel_package.as_str()
        };
        let identity = (package, target.name(name));
        if !names.insert(identity) {
            return Err(format!(
                "duplicate native target {:?} in profile {profile}",
                identity
            ));
        }
        incoming.insert(name.as_str(), target.fields.edges().count());
        for dependency in target.fields.edges() {
            users.entry(dependency).or_default().push(name);
        }
    }
    let mut ready: Vec<_> = incoming
        .iter()
        .filter(|(_, count)| **count == 0)
        .map(|(name, _)| *name)
        .collect();
    while let Some(name) = ready.pop() {
        incoming.remove(name);
        for user in users.get(name).into_iter().flatten() {
            let count = incoming
                .get_mut(user)
                .expect("dependent has not been visited");
            *count -= 1;
            if *count == 0 {
                ready.push(user);
            }
        }
    }
    if let Some((name, _)) = incoming.first_key_value() {
        return Err(format!(
            "target dependency cycle blocks {name:?} in profile {profile}"
        ));
    }
    Ok(())
}
