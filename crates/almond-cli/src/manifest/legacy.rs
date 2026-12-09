use super::{identifier, profile_identifier};
use crate::model::{
    Backend, Binding, Compiler, Condition, Dependencies, Extension, Launch, LegacyManifest, Mode,
    OptionDefinition, Package, Profile, ProfileOptions, ProjectSpec, Requirement, Runtime, Target,
    Visibility,
};
use serde::Deserialize;
use std::collections::{BTreeMap, BTreeSet};

type Result<T> = std::result::Result<T, String>;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Document {
    schema: Option<u16>,
    project: Project,
    package: Option<LegacyPackage>,
    #[serde(default)]
    options: BTreeMap<String, OptionDefinition>,
    #[serde(default)]
    profiles: BTreeMap<String, ProfileRow>,
    #[serde(default)]
    targets: BTreeMap<String, Target>,
    #[serde(default)]
    dependencies: Requirements,
    launch: Option<BTreeMap<String, LaunchRow>>,
    ide: Option<IdeRow>,
    #[serde(default)]
    extensions: BTreeMap<String, toml::Value>,
    #[serde(default)]
    xmake: XmakeSection,
    #[serde(default)]
    bazel: BazelSection,
    #[serde(default)]
    conan: ConanSection,
    tools: Option<toml::Value>,
    toolchain: Option<toml::Value>,
    #[serde(default)]
    quality: crate::settings::Quality,
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct XmakeSection {
    extensions: BTreeMap<String, toml::Value>,
    #[serde(flatten)]
    settings: crate::settings::Xmake,
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct ConanSection {
    extensions: BTreeMap<String, toml::Value>,
    #[serde(flatten)]
    settings: crate::settings::Conan,
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct BazelSection {
    extensions: BTreeMap<String, toml::Value>,
    modules: BTreeMap<String, String>,
    #[serde(flatten)]
    settings: crate::settings::Bazel,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Project {
    name: Option<String>,
    backend: Option<Backend>,
    #[serde(default)]
    backends: Vec<Backend>,
    cppstd: Option<u16>,
    default_profile: Option<String>,
    kind: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LegacyPackage {
    name: String,
    version: String,
    main_target: String,
    backend: Option<Backend>,
    components: Option<Vec<String>>,
}

#[derive(Deserialize)]
struct ProfileRow {
    #[serde(default)]
    compiler: Compiler,
    mode: Option<Mode>,
    cppstd: Option<u16>,
    runtime: Option<Runtime>,
    #[serde(flatten)]
    options: ProfileOptions,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LaunchRow {
    target: String,
    working_dir: Option<String>,
    #[serde(default)]
    args: Vec<String>,
    #[serde(default)]
    env: BTreeMap<String, String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct IdeRow {
    solution_dir: Option<String>,
}

#[derive(Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct Requirements {
    #[serde(default)]
    managed: bool,
    #[serde(default)]
    host: Vec<RequirementRow>,
    #[serde(default)]
    build: Vec<RequirementRow>,
    #[serde(default)]
    options: BTreeMap<String, Scalar>,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Scalar {
    Text(String),
    Bool(bool),
    Integer(i64),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RequirementRow {
    reference: String,
    #[serde(default)]
    bindings: Vec<BindingRow>,
    #[serde(default)]
    when: Condition,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct BindingRow {
    target: String,
    component: Option<String>,
    visibility: Option<Visibility>,
}

pub fn read(text: &str) -> Result<ProjectSpec> {
    let document: Document = toml::from_str(text).map_err(|error| error.to_string())?;
    let native = document.schema.is_none();
    if let Some(schema) = document.schema
        && !matches!(schema, 1 | 2)
    {
        return Err(format!("schema: expected 1 or 2, found {schema}"));
    }
    if document.schema != Some(2) && (document.launch.is_some() || document.ide.is_some()) {
        return Err("launch and ide require schema 2".into());
    }
    let mut extensions = BTreeMap::new();
    for (name, row) in document.extensions {
        insert_extension(&mut extensions, name, "extensions", row)?;
    }
    for (backend, rows) in [
        ("xmake", document.xmake.extensions),
        ("bazel", document.bazel.extensions),
        ("conan", document.conan.extensions),
    ] {
        let scope = format!("{backend}.extensions");
        for (name, mut row) in rows {
            let properties = row
                .as_table_mut()
                .ok_or_else(|| format!("{scope}.{name}: expected an extension table"))?;
            if properties
                .insert("backend".into(), backend.into())
                .is_some()
            {
                return Err(format!(
                    "{scope}.{name}.backend: selected by the containing table"
                ));
            }
            insert_extension(&mut extensions, name, &scope, row)?;
        }
    }
    let cppstd = standard(document.project.cppstd.unwrap_or(20), "project.cppstd")?;
    let default_profile = document
        .project
        .default_profile
        .unwrap_or_else(|| "debug".into());
    let (name, backend, backends, package) = if native {
        let name = document
            .project
            .name
            .filter(|name| !name.is_empty())
            .ok_or("project.name: required")?;
        let backend = document
            .project
            .backend
            .ok_or("project.backend: required")?;
        if document.package.is_some()
            || !document.targets.is_empty()
            || !document.options.is_empty()
            || !document.dependencies.host.is_empty()
            || !document.dependencies.build.is_empty()
            || !extensions.is_empty()
        {
            return Err(
                "native target and requirement definitions belong to the backend and conanfile.py"
                    .into(),
            );
        }
        (name, backend, vec![backend], None)
    } else {
        let backends = document.project.backends;
        let backend = document
            .project
            .backend
            .or_else(|| backends.first().copied())
            .filter(|backend| backends.contains(backend))
            .ok_or("project.backends: enable the selected backend")?;
        let package = document
            .package
            .ok_or("package: required in a managed manifest")?;
        let components = package
            .components
            .unwrap_or_else(|| vec![package.main_target.clone()]);
        (
            package.name,
            backend,
            backends,
            Some(Package {
                version: package.version,
                backend: Some(package.backend.unwrap_or(backend)),
                main_target: package.main_target,
                components,
            }),
        )
    };
    let profiles = document
        .profiles
        .into_iter()
        .map(|(name, row)| -> Result<_> {
            if native {
                profile_identifier(&name)
            } else {
                identifier(&name)
            }
            .map_err(|error| format!("profiles.{name}: {error}"))?;
            let mode = match (document.schema, row.mode) {
                (_, Some(mode)) => mode,
                (Some(2), None) => Mode::from_name(&name).ok_or_else(|| {
                    format!("profiles.{name}.mode: custom profiles must declare a mode")
                })?,
                (_, None) => Mode::Debug,
            };
            let cppstd = standard(
                row.cppstd.unwrap_or(cppstd),
                &format!("profiles.{name}.cppstd"),
            )?;
            Ok((
                name,
                Profile {
                    compiler: row.compiler,
                    mode,
                    cppstd,
                    runtime: row.runtime,
                    options: row.options,
                },
            ))
        })
        .collect::<Result<_>>()?;

    let targets = document.targets;
    for name in targets.keys() {
        identifier(name).map_err(|error| format!("targets.{name}: {error}"))?;
    }
    let target_names = targets
        .iter()
        .map(|(key, target)| (key.to_owned(), target.name(key).to_owned()))
        .collect();
    let managed_requirements = !native || document.dependencies.managed;
    let dependencies = if native {
        Dependencies::default()
    } else {
        Dependencies {
            host: document
                .dependencies
                .host
                .into_iter()
                .map(RequirementRow::convert)
                .collect(),
            build: document
                .dependencies
                .build
                .into_iter()
                .map(RequirementRow::convert)
                .collect(),
            options: document
                .dependencies
                .options
                .into_iter()
                .map(|(name, value)| {
                    let value = match value {
                        Scalar::Text(text) => text,
                        Scalar::Bool(value) => (if value { "True" } else { "False" }).to_owned(),
                        Scalar::Integer(value) => value.to_string(),
                    };
                    (name, value)
                })
                .collect(),
        }
    };
    let settings = crate::settings::Settings {
        project: crate::settings::read_legacy_tools(document.tools, document.toolchain)?,
        quality: document.quality,
        xmake: document.xmake.settings,
        bazel: document.bazel.settings,
        conan: document.conan.settings,
        ..Default::default()
    };
    let launches = document
        .launch
        .unwrap_or_default()
        .into_iter()
        .map(|(name, row)| -> Result<_> {
            let mut environment = BTreeMap::new();
            for (key, value) in row.env {
                let key = key.to_uppercase();
                if key.is_empty()
                    || key.trim() != key
                    || key.contains(['=', '\0', '\n', '\r'])
                    || [
                        "RUNFILES_DIR",
                        "RUNFILES_MANIFEST_FILE",
                        "RUNFILES_MANIFEST_ONLY",
                    ]
                    .contains(&key.as_str())
                    || value.contains(['\0', '\n', '\r'])
                    || environment.insert(key, value).is_some()
                {
                    return Err(format!(
                        "launch.{name}.env: invalid or duplicate Windows environment entry"
                    ));
                }
            }
            if row.args.iter().any(|arg| arg.contains(['\0', '\n', '\r'])) {
                return Err(format!("launch.{name}.args: expected single-line strings"));
            }
            Ok((
                name,
                Launch {
                    target: row.target,
                    directory: Some(
                        row.working_dir
                            .filter(|path| path != "./")
                            .unwrap_or_else(|| ".".into()),
                    ),
                    arguments: row.args,
                    environment,
                },
            ))
        })
        .collect::<Result<_>>()?;
    let solution_directory = document
        .ide
        .and_then(|row| row.solution_dir)
        .map(|path| if path == "./" { ".".into() } else { path });
    let package_version = package.as_ref().map(|row| row.version.clone());
    let main_target = package.as_ref().map(|row| row.main_target.clone());
    let spec = ProjectSpec {
        name,
        backend,
        backends,
        cppstd,
        native,
        native_kind: native.then(|| document.project.kind.unwrap_or_else(|| "app".into())),
        default_profile,
        profiles,
        options: document.options,
        package,
        bazel_modules: document.bazel.modules,
        extensions,
        targets,
        dependencies,
        dependency_file: None,
        solution_items: BTreeSet::new(),
        solution_directory,
        launches,
        ide_projects: BTreeMap::new(),
        project_guids: BTreeMap::new(),
        manifest_inputs: BTreeSet::from(["almond.toml".into()]),
        environment_inputs: BTreeSet::new(),
        settings,
        cli_options: BTreeMap::new(),
        legacy: Some(LegacyManifest {
            schema: document.schema,
            package_version,
            main_target,
            managed_requirements,
            target_names,
        }),
    };
    spec.profile(None)?;
    spec.validate_targets()?;
    Ok(spec)
}

fn insert_extension(
    extensions: &mut BTreeMap<String, Extension>,
    name: String,
    scope: &str,
    row: toml::Value,
) -> Result<()> {
    let field = format!("{scope}.{name}");
    identifier(&name).map_err(|error| format!("{field}: {error}"))?;
    let extension = row
        .try_into()
        .map_err(|error| format!("{field}: {error}"))?;
    if extensions.insert(name, extension).is_some() {
        return Err(format!("{field}: duplicate extension"));
    }
    Ok(())
}

impl RequirementRow {
    fn convert(self) -> Requirement {
        Requirement {
            reference: self.reference,
            options: BTreeMap::new(),
            when: self.when,
            bindings: self
                .bindings
                .into_iter()
                .map(|row| Binding {
                    target: row.target,
                    component: row.component.unwrap_or_else(|| "root".into()),
                    visibility: row.visibility.unwrap_or(Visibility::Private),
                })
                .collect(),
        }
    }
}

fn standard(value: u16, field: &str) -> Result<u16> {
    if matches!(value, 20 | 23) {
        return Ok(value);
    }
    Err(format!("{field}: expected 20 or 23, found {value}"))
}
