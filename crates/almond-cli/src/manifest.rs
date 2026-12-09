use crate::model::{
    Backend, Binding, Dependencies, IdeProject, IdeProjectOptions, Launch, Mode, OptionDefinition,
    Package, Profile, ProfileSpec, ProjectSpec, Requirement, Target, TargetVariant, Visibility,
};
use crate::settings::{Quality, Settings, ToolPaths};
use mlua::{
    Error as LuaError, FromLuaMulti, HookTriggers, Lua, LuaOptions, LuaSerdeExt, StdLib, Value,
    VmState,
};
use serde::de::DeserializeOwned;
use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};
use std::rc::Rc;
use thiserror::Error;

pub mod style;

const FILE: &str = "almond.lua";

#[derive(Debug, Error)]
pub enum Error {
    #[error("cannot open {path}: {source}")]
    Io {
        path: PathBuf,
        source: std::io::Error,
    },
    #[error("no {FILE} found from {0}")]
    NotFound(PathBuf),
    #[error("{0}: {1}")]
    Invalid(PathBuf, String),
}

#[derive(Clone, Default)]
enum Scope {
    #[default]
    Root,
    Workspace,
    Profile(String),
    Target(String),
    Host(usize),
    Launch(String),
}

#[derive(Default)]
struct Draft {
    scope: Scope,
    name: Option<String>,
    backend: Backend,
    backends: Option<Vec<Backend>>,
    cppstd: Option<u16>,
    native: bool,
    native_kind: Option<String>,
    default_profile: Option<String>,
    profiles: BTreeMap<String, ProfileSpec>,
    targets: BTreeMap<String, Target>,
    dependencies: Dependencies,
    dependency_file: Option<PathBuf>,
    solution_items: BTreeSet<String>,
    solution_directory: Option<String>,
    launches: BTreeMap<String, Launch>,
    ide_projects: BTreeMap<String, IdeProject>,
    package: Option<Package>,
    bazel_modules: BTreeMap<String, String>,
    extensions: BTreeMap<String, crate::model::Extension>,
    options: BTreeMap<String, OptionDefinition>,
    project_guids: BTreeMap<String, String>,
    tools: ToolPaths,
    quality: Quality,
    xmake: crate::settings::Xmake,
    bazel: crate::settings::Bazel,
    conan: crate::settings::Conan,
    manifest_inputs: BTreeSet<PathBuf>,
    environment_inputs: BTreeSet<String>,
}

impl Draft {
    fn workspace(&self) -> mlua::Result<()> {
        if matches!(self.scope, Scope::Workspace) {
            Ok(())
        } else {
            Err(runtime("expected a workspace setting"))
        }
    }

    fn started(&self) -> mlua::Result<()> {
        if self.name.is_some() {
            Ok(())
        } else {
            Err(runtime(
                "declare workspace before profiles, targets and dependencies",
            ))
        }
    }

    fn profile(&mut self) -> mlua::Result<&mut ProfileSpec> {
        match &self.scope {
            Scope::Profile(name) => Ok(self.profiles.get_mut(name).expect("active profile")),
            _ => Err(runtime("expected a profile setting")),
        }
    }

    fn target(&mut self) -> mlua::Result<&mut Target> {
        match &self.scope {
            Scope::Target(name) => Ok(self.targets.get_mut(name).expect("active target")),
            _ => Err(runtime("expected a target setting")),
        }
    }

    fn launch(&mut self) -> mlua::Result<&mut Launch> {
        match &self.scope {
            Scope::Launch(name) => Ok(self.launches.get_mut(name).expect("active launch")),
            _ => Err(runtime("expected a launch setting")),
        }
    }

    fn finish(self) -> Result<ProjectSpec, String> {
        let cppstd = self.cppstd.unwrap_or(20);
        let profiles = self
            .profiles
            .into_iter()
            .map(|(name, row)| {
                let mode = row
                    .mode
                    .or_else(|| Mode::from_name(&name))
                    .ok_or_else(|| format!("profile {name:?} needs an explicit mode"))?;
                Ok((
                    name,
                    Profile {
                        compiler: row.compiler,
                        cppstd: row.cppstd.unwrap_or(cppstd),
                        mode,
                        runtime: row.runtime,
                        options: row.options,
                    },
                ))
            })
            .collect::<Result<_, String>>()?;
        if self.native && !self.targets.is_empty() {
            return Err("native target definitions belong to the backend".into());
        }
        if !self.native && self.targets.is_empty() {
            return Err("a managed workspace must declare a target".into());
        }
        if self.native && self.dependency_file.is_some() {
            return Err("native Conan requirements belong to conanfile.py".into());
        }
        let project = ProjectSpec {
            name: self
                .name
                .ok_or_else(|| "missing workspace declaration".to_owned())?,
            backend: self.backend,
            backends: self.backends.unwrap_or_else(|| vec![self.backend]),
            cppstd,
            native: self.native,
            native_kind: self.native_kind,
            default_profile: self.default_profile.unwrap_or_else(|| "debug".into()),
            profiles,
            options: self.options,
            package: self.package,
            bazel_modules: self.bazel_modules,
            extensions: self.extensions,
            targets: self.targets,
            dependencies: self.dependencies,
            dependency_file: self.dependency_file,
            solution_items: self.solution_items,
            solution_directory: self.solution_directory,
            launches: self.launches,
            ide_projects: self.ide_projects,
            project_guids: self.project_guids,
            manifest_inputs: self.manifest_inputs,
            environment_inputs: self.environment_inputs,
            settings: Settings {
                project: self.tools,
                quality: self.quality,
                xmake: self.xmake,
                bazel: self.bazel,
                conan: self.conan,
                ..Settings::default()
            },
            cli_options: BTreeMap::new(),
            legacy: None,
        };
        project.profile(None)?;
        project.validate_targets()?;
        Ok(project)
    }
}

pub fn discover(start: &Path) -> Result<PathBuf, Error> {
    let start = dunce::canonicalize(start).map_err(|source| Error::Io {
        path: start.into(),
        source,
    })?;
    for root in start.ancestors() {
        let lua = exists(&root.join(FILE))?;
        let toml = exists(&root.join("almond.toml"))?;
        match (lua, toml) {
            (true, false) => return Ok(root.into()),
            (true, true) => {
                return Err(Error::Invalid(
                    root.into(),
                    "both almond.lua and almond.toml are active".into(),
                ));
            }
            (false, true) => return Ok(root.into()),
            (false, false) => {}
        }
    }
    Err(Error::NotFound(start))
}

fn exists(path: &Path) -> Result<bool, Error> {
    path.try_exists().map_err(|source| Error::Io {
        path: path.into(),
        source,
    })
}

pub fn read(root: &Path) -> Result<ProjectSpec, Error> {
    let path = root.join(FILE);
    let mut project = if exists(&path)? {
        evaluate(root).map_err(|error| Error::Invalid(path, error))
    } else {
        let legacy = root.join("almond.toml");
        let text = std::fs::read_to_string(&legacy).map_err(|source| Error::Io {
            path: legacy.clone(),
            source,
        })?;
        read_legacy(&text).map_err(|error| Error::Invalid(legacy, error))
    }?;
    let local_name = "almond.local.toml";
    let local = root.join(local_name);
    if exists(&local)? {
        let text = std::fs::read_to_string(&local).map_err(|source| Error::Io {
            path: local.clone(),
            source,
        })?;
        project.settings.local =
            crate::settings::read_local(&text).map_err(|error| Error::Invalid(local, error))?;
        project.manifest_inputs.insert(local_name.into());
    }
    Ok(project)
}

pub(crate) fn read_legacy(source: &str) -> Result<ProjectSpec, String> {
    legacy::read(source)
}

fn evaluate(root: &Path) -> Result<ProjectSpec, String> {
    evaluate_source(root, None)
}

pub(super) fn evaluate_source(root: &Path, source: Option<&str>) -> Result<ProjectSpec, String> {
    let run = || -> mlua::Result<ProjectSpec> {
        let lua = Lua::new_with(
            StdLib::STRING | StdLib::TABLE | StdLib::UTF8,
            LuaOptions::default(),
        )?;
        lua.set_memory_limit(32 * 1024 * 1024)?;
        let remaining = Cell::new(1_000u32);
        lua.set_hook(
            HookTriggers::new().every_nth_instruction(1_000),
            move |_, _| {
                let ticks = remaining
                    .get()
                    .checked_sub(1)
                    .ok_or_else(|| runtime("Lua instruction limit exceeded"))?;
                remaining.set(ticks);
                Ok(VmState::Continue)
            },
        )?;
        for name in ["load", "loadfile", "dofile", "pcall", "xpcall", "print"] {
            lua.globals().set(name, Value::Nil)?;
        }
        let draft = Rc::new(RefCell::new(Draft::default()));
        register(&lua, &draft)?;
        let imports = Rc::new(Imports {
            root: root.into(),
            active: RefCell::new(Vec::new()),
            draft: Rc::clone(&draft),
        });
        let module = Rc::clone(&imports);
        lua.globals().set(
            "include",
            lua.create_function(move |lua, path: String| module.include(lua, &path))?,
        )?;
        let module = Rc::clone(&imports);
        lua.globals().set(
            "dependencyfile",
            lua.create_function(move |_, path: String| module.dependency_file(&path))?,
        )?;
        let workspace = root.to_owned();
        lua.globals().set(
            "workspacepath",
            lua.create_function(move |_, path: Option<String>| {
                let path = path.unwrap_or_default();
                if !path.is_empty() {
                    validate_path(&path)?;
                }
                lua_path(&workspace.join(path))
            })?,
        )?;
        lua.globals().set(
            "pathjoin",
            lua.create_function(|_, (base, parts): (String, mlua::Variadic<String>)| {
                if base.is_empty() || base.contains('\0') {
                    return Err(runtime("pathjoin needs a nonempty base path"));
                }
                let mut path = PathBuf::from(base);
                for part in parts {
                    validate_path(&part)?;
                    path.push(part);
                }
                lua_path(&path)
            })?,
        )?;
        if let Some(source) = source {
            draft.borrow_mut().manifest_inputs.insert(FILE.into());
            lua.load(source)
                .set_name(format!("@{}", root.join(FILE).display()))
                .exec()?;
        } else {
            imports.include(&lua, FILE)?;
        }
        let completed = std::mem::take(&mut *draft.borrow_mut());
        completed.finish().map_err(runtime)
    };
    run().map_err(|error| error.to_string())
}

struct Imports {
    root: PathBuf,
    active: RefCell<Vec<PathBuf>>,
    draft: Rc<RefCell<Draft>>,
}

impl Imports {
    fn dependency_file(&self, path: &str) -> mlua::Result<()> {
        let mut draft = self.draft.borrow_mut();
        draft.workspace()?;
        if draft.dependency_file.is_some()
            || !draft.dependencies.host.is_empty()
            || !draft.dependencies.build.is_empty()
            || !draft.dependencies.options.is_empty()
        {
            return Err(runtime("choose one owner for Conan requirements"));
        }
        validate_path(path)?;
        let requested = self.root.join(path);
        let resolved = dunce::canonicalize(&requested)
            .map_err(|error| runtime(format!("cannot resolve {}: {error}", requested.display())))?;
        let relative = resolved
            .strip_prefix(&self.root)
            .map_err(|_| runtime("dependency file must stay inside the workspace"))?;
        if resolved
            .extension()
            .is_none_or(|ext| !ext.eq_ignore_ascii_case("toml"))
        {
            return Err(runtime("dependencyfile expects a TOML file"));
        }
        let contents = std::fs::read_to_string(&resolved)
            .map_err(|error| runtime(format!("cannot read {}: {error}", resolved.display())))?;
        draft.dependencies = dependency_file::parse(&contents)
            .map_err(|error| runtime(format!("{}: {error}", resolved.display())))?;
        draft.manifest_inputs.insert(relative.to_owned());
        draft.dependency_file = Some(relative.to_owned());
        Ok(())
    }

    fn include(&self, lua: &Lua, path: &str) -> mlua::Result<()> {
        validate_path(path)?;
        let directory = self
            .active
            .borrow()
            .last()
            .and_then(|path| path.parent())
            .unwrap_or(&self.root)
            .to_owned();
        let requested = directory.join(path);
        let resolved = dunce::canonicalize(&requested).map_err(|error| {
            runtime(format!(
                "cannot resolve Lua input {}: {error}",
                requested.display()
            ))
        })?;
        let relative = resolved.strip_prefix(&self.root).map_err(|_| {
            runtime(format!(
                "Lua input leaves the workspace: {}",
                requested.display()
            ))
        })?;
        if self.active.borrow().contains(&resolved) {
            return Err(runtime(format!(
                "Lua include cycle at {}",
                relative.display()
            )));
        }
        let source = std::fs::read_to_string(&resolved)
            .map_err(|error| runtime(format!("cannot read {}: {error}", resolved.display())))?;
        self.active.borrow_mut().push(resolved.clone());
        let scope = self.draft.borrow().scope.clone();
        self.draft
            .borrow_mut()
            .manifest_inputs
            .insert(relative.into());
        let result = lua
            .load(&source)
            .set_name(format!("@{}", resolved.display()))
            .exec();
        self.draft.borrow_mut().scope = scope;
        self.active.borrow_mut().pop();
        result
    }
}

fn runtime(message: impl Into<String>) -> LuaError {
    LuaError::RuntimeError(message.into())
}

fn command<A: FromLuaMulti, R: mlua::IntoLuaMulti>(
    lua: &Lua,
    draft: &Rc<RefCell<Draft>>,
    name: &str,
    apply: impl Fn(&Lua, &mut Draft, A) -> mlua::Result<R> + 'static,
) -> mlua::Result<()> {
    let draft = Rc::clone(draft);
    lua.globals().set(
        name,
        lua.create_function(move |lua, args| apply(lua, &mut draft.borrow_mut(), args))?,
    )
}

pub(crate) fn identifier(value: &str) -> mlua::Result<()> {
    if !value
        .bytes()
        .next()
        .is_some_and(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
        || !value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
    {
        return Err(runtime(format!("invalid identifier {value:?}")));
    }
    Ok(())
}

pub(crate) fn profile_identifier(value: &str) -> mlua::Result<()> {
    if value
        .as_bytes()
        .first()
        .is_none_or(|byte| !byte.is_ascii_alphanumeric())
        || !value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.'))
    {
        return Err(runtime(format!("invalid profile name {value:?}")));
    }
    Ok(())
}

pub(crate) fn project_guid(value: &str) -> mlua::Result<String> {
    let value = value
        .strip_prefix('{')
        .and_then(|value| value.strip_suffix('}'))
        .unwrap_or(value);
    if value.len() != 36
        || !value.bytes().enumerate().all(|(index, ch)| {
            if [8, 13, 18, 23].contains(&index) {
                ch == b'-'
            } else {
                ch.is_ascii_hexdigit()
            }
        })
    {
        return Err(runtime(format!("invalid project GUID {value:?}")));
    }
    Ok(value.to_ascii_uppercase())
}

fn field<T: DeserializeOwned>(lua: &Lua, value: Value) -> mlua::Result<T> {
    lua.from_value(value)
}

fn reference(value: &str) -> mlua::Result<&str> {
    let (name, version) = value
        .split_once('/')
        .ok_or_else(|| runtime("expected Conan name/version"))?;
    identifier(name)?;
    let range = version
        .strip_prefix('[')
        .and_then(|value| value.split_once(']'));
    let uses_range_spaces = range.is_some_and(|(bounds, suffix)| {
        !bounds.is_empty()
            && bounds.chars().all(|ch| ch == ' ' || !ch.is_whitespace())
            && !suffix.chars().any(char::is_whitespace)
    });
    if version.is_empty()
        || version.contains('\0')
        || (version.chars().any(char::is_whitespace) && !uses_range_spaces)
    {
        return Err(runtime(format!("invalid Conan reference {value:?}")));
    }
    Ok(name)
}

fn target_paths(values: Vec<String>) -> mlua::Result<Vec<String>> {
    for value in &values {
        validate_path(value)?;
    }
    Ok(values)
}

pub(crate) fn validate_path(path: &str) -> mlua::Result<()> {
    if path.is_empty()
        || path.starts_with(['/', '\\'])
        || path.contains([':', '\0'])
        || path.split(['/', '\\']).any(|segment| segment == "..")
    {
        return Err(runtime(format!(
            "expected a workspace-relative path, got {path:?}"
        )));
    }
    Ok(())
}

fn lua_path(path: &Path) -> mlua::Result<String> {
    path.to_str()
        .map(str::to_owned)
        .ok_or_else(|| runtime("Lua paths require UTF-8"))
}

fn external_paths(values: Vec<String>) -> mlua::Result<Vec<String>> {
    for path in &values {
        if !Path::new(path).is_absolute() || path.contains('\0') {
            return Err(runtime(format!(
                "expected an absolute external path, got {path:?}"
            )));
        }
    }
    Ok(values)
}

pub(crate) fn validate_target_fields(fields: &crate::model::TargetFields) -> mlua::Result<()> {
    for path in fields
        .sources
        .iter()
        .chain(&fields.headers)
        .chain(&fields.exclude_sources)
        .chain(&fields.resources)
        .chain(&fields.winresources)
        .chain(&fields.natvis)
        .chain(&fields.public_includes)
        .chain(&fields.private_includes)
    {
        validate_path(path)?;
    }
    for path in &fields.generated {
        validate_path(path)?;
        if path.contains(['*', '?', '[', '{']) {
            return Err(runtime("generated files require exact paths"));
        }
    }
    if let Some(pch) = &fields.pch {
        validate_path(&pch.header)?;
        if pch.header.contains(['*', '?', '[', '{']) {
            return Err(runtime("a precompiled header requires an exact path"));
        }
        for path in &pch.exclude {
            validate_path(path)?;
        }
    }
    for path in fields.external_includes.iter().chain(&fields.library_dirs) {
        if !Path::new(path).is_absolute() || path.contains('\0') {
            return Err(runtime(format!(
                "expected an absolute SDK path, got {path:?}"
            )));
        }
    }
    Ok(())
}

fn register(lua: &Lua, draft: &Rc<RefCell<Draft>>) -> mlua::Result<()> {
    command(lua, draft, "workspace", |_, d, name: String| {
        identifier(&name)?;
        if d.name.is_some() {
            return Err(runtime("workspace was already declared"));
        }
        d.name = Some(name);
        d.scope = Scope::Workspace;
        Ok(())
    })?;
    command(lua, draft, "native", |_, d, ()| {
        d.workspace()?;
        d.native = true;
        Ok(())
    })?;
    command(lua, draft, "nativekind", |_, d, value: String| {
        d.workspace()?;
        if !d.native || !matches!(value.as_str(), "app" | "library") {
            return Err(runtime(
                "nativekind needs a native workspace and app or library",
            ));
        }
        d.native_kind = Some(value);
        Ok(())
    })?;
    command(lua, draft, "backend", |lua, d, value: Value| {
        d.workspace()?;
        d.backend = field(lua, value)?;
        Ok(())
    })?;
    command(lua, draft, "backends", |lua, d, value: Value| {
        d.workspace()?;
        d.backends = Some(field(lua, value)?);
        Ok(())
    })?;
    command(lua, draft, "options", |lua, d, value: Value| {
        d.workspace()?;
        d.options = field(lua, value)?;
        Ok(())
    })?;
    command(lua, draft, "bazelmodules", |lua, d, value: Value| {
        d.workspace()?;
        let modules: BTreeMap<String, String> = lua.from_value(value)?;
        for (name, version) in modules {
            if d.bazel_modules.insert(name.clone(), version).is_some() {
                return Err(runtime(format!("duplicate Bazel module {name:?}")));
            }
        }
        Ok(())
    })?;
    command(lua, draft, "package", |lua, d, value: Value| {
        d.workspace()?;
        d.package = Some(field(lua, value)?);
        Ok(())
    })?;
    command(
        lua,
        draft,
        "extension",
        |lua, d, (id, value): (String, Value)| {
            d.started()?;
            identifier(&id)?;
            if d.native {
                return Err(runtime("native extensions belong to the native builder"));
            }
            if d.extensions
                .insert(id.clone(), field(lua, value)?)
                .is_some()
            {
                return Err(runtime(format!("duplicate extension {id:?}")));
            }
            Ok(())
        },
    )?;
    command(
        lua,
        draft,
        "projectguids",
        |_, d, values: BTreeMap<String, String>| {
            d.workspace()?;
            for (target, guid) in values {
                d.project_guids.insert(target, project_guid(&guid)?);
            }
            Ok(())
        },
    )?;
    command(
        lua,
        draft,
        "conanoptions",
        |_, d, value: BTreeMap<String, String>| {
            d.workspace()?;
            if d.dependency_file.is_some() {
                return Err(runtime("declare Conan options in the dependency file"));
            }
            d.dependencies.options = value;
            Ok(())
        },
    )?;
    command(lua, draft, "defaultprofile", |_, d, value: String| {
        d.workspace()?;
        profile_identifier(&value)?;
        d.default_profile = Some(value);
        Ok(())
    })?;
    command(lua, draft, "solutionitems", |_, d, values: Vec<String>| {
        d.workspace()?;
        d.solution_items.extend(target_paths(values)?);
        Ok(())
    })?;
    command(lua, draft, "solutiondir", |_, d, value: String| {
        d.workspace()?;
        validate_path(&value)?;
        d.solution_directory = Some(value);
        Ok(())
    })?;
    command(lua, draft, "tools", |lua, d, value: Value| {
        d.workspace()?;
        d.tools = field(lua, value)?;
        Ok(())
    })?;
    command(lua, draft, "qualitysettings", |lua, d, value: Value| {
        d.workspace()?;
        d.quality = field(lua, value)?;
        Ok(())
    })?;
    command(lua, draft, "xmakesettings", |lua, d, value: Value| {
        d.workspace()?;
        d.xmake = field(lua, value)?;
        Ok(())
    })?;
    command(lua, draft, "bazelsettings", |lua, d, value: Value| {
        d.workspace()?;
        d.bazel = field(lua, value)?;
        Ok(())
    })?;
    command(lua, draft, "conansettings", |lua, d, value: Value| {
        d.workspace()?;
        d.conan = field(lua, value)?;
        Ok(())
    })?;
    command(
        lua,
        draft,
        "ideproject",
        |lua, d, (name, path, value): (String, String, Value)| {
            d.workspace()?;
            if name.is_empty()
                || name.contains(['"', '\r', '\n', '\t', '\0'])
                || matches!(name.as_str(), "Refresh Solution" | "Solution Items")
            {
                return Err(runtime("invalid IDE project name"));
            }
            validate_path(&path)?;
            let mut options = if value.is_nil() {
                IdeProjectOptions::default()
            } else {
                field(lua, value)?
            };
            options.group = options.group.map(group_name).transpose()?;
            if d.ide_projects.contains_key(&name) {
                return Err(runtime(format!("duplicate IDE project {name:?}")));
            }
            d.ide_projects.insert(name, IdeProject { path, options });
            Ok(())
        },
    )?;
    command(lua, draft, "cppstd", |_, d, value: u16| {
        if !matches!(value, 20 | 23) {
            return Err(runtime("cppstd must be 20 or 23"));
        }
        match d.scope {
            Scope::Workspace => d.cppstd = Some(value),
            _ => d.profile()?.cppstd = Some(value),
        }
        Ok(())
    })?;
    command(lua, draft, "profile", |_, d, name: String| {
        d.started()?;
        profile_identifier(&name)?;
        if d.profiles.contains_key(&name) {
            return Err(runtime(format!("duplicate profile {name:?}")));
        }
        d.profiles.insert(name.clone(), ProfileSpec::default());
        d.scope = Scope::Profile(name);
        Ok(())
    })?;
    command(lua, draft, "mode", |lua, d, value: Value| {
        d.profile()?.mode = Some(field(lua, value)?);
        Ok(())
    })?;
    command(lua, draft, "compiler", |lua, d, value: Value| {
        d.profile()?.compiler = field(lua, value)?;
        Ok(())
    })?;
    command(lua, draft, "runtime", |lua, d, value: Value| {
        d.profile()?.runtime = Some(field(lua, value)?);
        Ok(())
    })?;
    command(lua, draft, "profilesettings", |lua, d, value: Value| {
        d.profile()?.options = field(lua, value)?;
        Ok(())
    })?;
    command(lua, draft, "project", |_, d, name: String| {
        d.started()?;
        identifier(&name)?;
        if d.targets.contains_key(&name) {
            return Err(runtime(format!("duplicate target {name:?}")));
        }
        d.targets.insert(name.clone(), Target::default());
        d.scope = Scope::Target(name);
        Ok(())
    })?;
    command(lua, draft, "kind", |lua, d, value: Value| {
        d.target()?.kind = Some(field(lua, value)?);
        Ok(())
    })?;
    command(lua, draft, "targetsettings", |lua, d, value: Value| {
        *d.target()? = field(lua, value)?;
        Ok(())
    })?;
    command(lua, draft, "targetwhen", |lua, d, value: Value| {
        d.target()?.when = field(lua, value)?;
        Ok(())
    })?;
    command(lua, draft, "targetvariant", |lua, d, value: Value| {
        let variant: TargetVariant = field(lua, value)?;
        d.target()?.variants.push(variant);
        Ok(())
    })?;
    command(lua, draft, "projectgroup", |_, d, value: String| {
        d.target()?.ide_group = Some(group_name(value)?);
        Ok(())
    })?;
    command(lua, draft, "buildinide", |_, d, value: bool| {
        d.target()?.ide_build = Some(value);
        Ok(())
    })?;
    command(lua, draft, "launch", |_, d, name: String| {
        d.started()?;
        identifier(&name)?;
        if d.launches.contains_key(&name) {
            return Err(runtime(format!("duplicate launch {name:?}")));
        }
        d.launches.insert(name.clone(), Launch::default());
        d.scope = Scope::Launch(name);
        Ok(())
    })?;
    command(lua, draft, "launch_target", |_, d, name: String| {
        if name.is_empty() || name.contains('\0') || name.starts_with('-') {
            return Err(runtime("invalid launch target"));
        }
        d.launch()?.target = name;
        Ok(())
    })?;
    command(lua, draft, "working_directory", |_, d, value: String| {
        validate_path(&value)?;
        d.launch()?.directory = Some(value);
        Ok(())
    })?;
    command(lua, draft, "arguments", |_, d, values: Vec<String>| {
        if values.iter().any(|value| value.contains('\0')) {
            return Err(runtime("launch arguments cannot contain NUL"));
        }
        d.launch()?.arguments.extend(values);
        Ok(())
    })?;
    command(
        lua,
        draft,
        "environment",
        |_, d, values: BTreeMap<String, String>| {
            let launch = d.launch()?;
            for (name, value) in values {
                if name.is_empty()
                    || name.contains(['=', '\0', '\n', '\r'])
                    || value.contains(['\0', '\n', '\r'])
                {
                    return Err(runtime("invalid launch environment entry"));
                }
                if launch.environment.keys().any(|existing| {
                    if cfg!(windows) {
                        existing.eq_ignore_ascii_case(&name)
                    } else {
                        existing == &name
                    }
                }) {
                    return Err(runtime(format!(
                        "duplicate launch environment name {name:?}"
                    )));
                }
                launch.environment.insert(name, value);
            }
            Ok(())
        },
    )?;
    command(lua, draft, "files", |_, d, paths: Vec<String>| {
        d.target()?.fields.sources.extend(target_paths(paths)?);
        Ok(())
    })?;
    command(lua, draft, "headers", |_, d, paths: Vec<String>| {
        d.target()?.fields.headers.extend(target_paths(paths)?);
        Ok(())
    })?;
    command(lua, draft, "resources", |_, d, paths: Vec<String>| {
        d.target()?.fields.resources.extend(target_paths(paths)?);
        Ok(())
    })?;
    command(lua, draft, "winresources", |_, d, paths: Vec<String>| {
        d.target()?.fields.winresources.extend(target_paths(paths)?);
        Ok(())
    })?;
    command(lua, draft, "natvis", |_, d, paths: Vec<String>| {
        d.target()?.fields.natvis.extend(target_paths(paths)?);
        Ok(())
    })?;
    command(lua, draft, "generatedfiles", |_, d, paths: Vec<String>| {
        d.target()?.fields.generated.extend(target_paths(paths)?);
        Ok(())
    })?;
    command(lua, draft, "pch", |lua, d, value: Value| {
        let target = d.target()?;
        if target.fields.pch.is_some() {
            return Err(runtime("a target may declare one C++ precompiled header"));
        }
        target.fields.pch = Some(field(lua, value)?);
        Ok(())
    })?;
    command(
        lua,
        draft,
        "publicincludedirs",
        |_, d, paths: Vec<String>| {
            d.target()?
                .fields
                .public_includes
                .extend(target_paths(paths)?);
            Ok(())
        },
    )?;
    command(lua, draft, "targetdeps", |_, d, values: Vec<String>| {
        d.target()?.fields.deps.extend(values);
        Ok(())
    })?;
    command(
        lua,
        draft,
        "externalincludedirs",
        |_, d, paths: Vec<String>| {
            d.target()?
                .fields
                .external_includes
                .extend(external_paths(paths)?);
            Ok(())
        },
    )?;
    command(lua, draft, "externallibdirs", |_, d, paths: Vec<String>| {
        d.target()?
            .fields
            .library_dirs
            .extend(external_paths(paths)?);
        Ok(())
    })?;
    command(lua, draft, "syslinks", |_, d, values: Vec<String>| {
        d.target()?.fields.syslinks.extend(values);
        Ok(())
    })?;
    command(lua, draft, "hostrequire", |_, d, value: String| {
        d.started()?;
        if d.dependency_file.is_some() {
            return Err(runtime(
                "declare host requirements in the selected dependencyfile",
            ));
        }
        add_requirement(&mut d.dependencies.host, value)?;
        d.scope = Scope::Host(d.dependencies.host.len() - 1);
        Ok(())
    })?;
    command(lua, draft, "buildrequire", |_, d, value: String| {
        d.started()?;
        if d.dependency_file.is_some() {
            return Err(runtime(
                "declare build requirements in the selected dependencyfile",
            ));
        }
        add_requirement(&mut d.dependencies.build, value)?;
        d.scope = Scope::Root;
        Ok(())
    })?;
    command(
        lua,
        draft,
        "requirementsettings",
        |lua, d, (context, reference, value): (String, String, Value)| {
            d.started()?;
            if d.dependency_file.is_some() {
                return Err(runtime(
                    "declare requirements in the selected dependencyfile",
                ));
            }
            let rows = match context.as_str() {
                "host" => &mut d.dependencies.host,
                "build" => &mut d.dependencies.build,
                _ => return Err(runtime("expected host or build requirement")),
            };
            let options: RequirementSettings = field(lua, value)?;
            add_requirement(rows, reference)?;
            let row = rows.last_mut().expect("added requirement");
            row.options = options.options;
            row.when = options.when;
            if context == "host" {
                d.scope = Scope::Host(rows.len() - 1);
            }
            Ok(())
        },
    )?;
    command(
        lua,
        draft,
        "component",
        |lua, d, (target, component, visibility): (String, String, Value)| {
            let Scope::Host(index) = d.scope else {
                return Err(runtime("component requires an active hostrequire"));
            };
            let visibility = if visibility.is_nil() {
                Visibility::Private
            } else {
                field(lua, visibility)?
            };
            d.dependencies.host[index].bindings.push(Binding {
                target,
                component,
                visibility,
            });
            Ok(())
        },
    )?;
    command(lua, draft, "env", |_, d, key: String| {
        if key.is_empty() || key.contains(['=', '\0']) {
            return Err(runtime(format!(
                "invalid environment variable name {key:?}"
            )));
        }
        d.environment_inputs.insert(key.clone());
        match std::env::var(&key) {
            Ok(value) => Ok(Some(value)),
            Err(std::env::VarError::NotPresent) => Ok(None),
            Err(error) => Err(runtime(format!(
                "cannot read environment variable {key:?}: {error}"
            ))),
        }
    })
}

pub fn group_name(value: impl AsRef<str>) -> mlua::Result<String> {
    let value = value.as_ref();
    validate_path(value)?;
    let value = value.replace('\\', "/");
    if value.contains(['"', '\r', '\n', '\t'])
        || value.split('/').any(|name| name.is_empty() || name == ".")
        || value
            .split('/')
            .next()
            .is_some_and(|name| name.eq_ignore_ascii_case("Solution Items"))
    {
        return Err(runtime("invalid or reserved solution group name"));
    }
    Ok(value)
}

fn add_requirement(rows: &mut Vec<Requirement>, value: String) -> mlua::Result<()> {
    let name = reference(&value)?;
    if rows.iter().any(|row| {
        row.reference
            .split_once('/')
            .is_some_and(|(existing, _)| existing == name)
    }) {
        return Err(runtime(format!("duplicate Conan requirement {name:?}")));
    }
    rows.push(Requirement {
        reference: value,
        bindings: Vec::new(),
        options: BTreeMap::new(),
        when: crate::model::Condition::default(),
    });
    Ok(())
}

#[derive(Default, serde::Deserialize)]
#[serde(default, deny_unknown_fields)]
struct RequirementSettings {
    options: BTreeMap<String, String>,
    when: crate::model::Condition,
}
pub(crate) mod dependency_file;
mod legacy;
