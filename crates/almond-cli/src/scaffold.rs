use crate::manifest;
use crate::model::Backend;
use crate::project_edit::{self, Integration};
use crate::settings::{Tool, ToolPaths};
use crate::storage::workspace_directory;
use clap::{Args, ValueEnum};
use serde::Serialize;
use std::collections::BTreeMap;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Args)]
pub struct Init {
    #[command(flatten)]
    settings: Settings,
    /// Create a project whose targets are declared in almond.lua.
    #[arg(long, conflicts_with = "native")]
    managed: bool,
    /// Create a project with native Conan and builder definitions.
    #[arg(long)]
    native: bool,
    /// Also enable another backend for a managed workspace.
    #[arg(long)]
    also_backend: Vec<Backend>,
}

#[derive(Args)]
pub struct Settings {
    /// Destination, relative to the workspace flag if present.
    path: Option<PathBuf>,
    /// Name of the registered workspace. Defaults to the destination directory name.
    #[arg(long)]
    name: Option<String>,
    /// Native backend to use.
    #[arg(long)]
    backend: Option<Backend>,
    /// C++ language baseline.
    #[arg(long)]
    cppstd: Option<u16>,
    /// Scaffold an application or a library.
    #[arg(long)]
    kind: Option<Kind>,
    /// Use Lua by default, or select TOML during the migration period.
    #[arg(long)]
    manifest_format: Option<ManifestFormat>,
    /// Prepare locks from cached inputs and installed tools.
    #[arg(long)]
    offline: bool,
    /// Write project files and defer toolchain preparation until the first build.
    #[arg(long)]
    scaffold_only: bool,
    /// Enable an optional workspace integration. Repeat for multiple integrations.
    #[arg(long = "with", value_name = "NAME")]
    integrations: Vec<Integration>,
}

#[derive(Clone, Copy, ValueEnum, PartialEq, Eq)]
enum Kind {
    App,
    Library,
}

#[derive(Clone, Copy, ValueEnum, PartialEq, Eq)]
enum ManifestFormat {
    Lua,
    Toml,
}

impl ManifestFormat {
    fn file(self) -> &'static str {
        match self {
            Self::Lua => "almond.lua",
            Self::Toml => "almond.toml",
        }
    }
}

#[derive(Serialize)]
pub struct Report {
    root: PathBuf,
    manifest: PathBuf,
    project: String,
    native: bool,
    created: Vec<PathBuf>,
    prepared: bool,
}

pub fn init(start: &Path, options: Init, tools: ToolPaths) -> Result<Report> {
    let mode = if options.native {
        Some(true)
    } else if options.managed {
        Some(false)
    } else {
        None
    };
    if options.native && !options.also_backend.is_empty() {
        return Err("--also-backend is only available for managed projects".into());
    }
    register(
        start,
        options.settings,
        mode,
        true,
        &options.also_backend,
        tools,
    )
}

pub fn adopt(start: &Path, options: Settings, tools: ToolPaths) -> Result<Report> {
    register(start, options, Some(true), false, &[], tools)
}

fn register(
    start: &Path,
    settings: Settings,
    mode: Option<bool>,
    initialize: bool,
    also_backend: &[Backend],
    tools: ToolPaths,
) -> Result<Report> {
    let mut report = create(start, &settings, mode, initialize, also_backend)?;
    if !settings.integrations.is_empty() {
        project_edit::enable_features(&report.root, &report.project, &settings.integrations, None)?;
    }
    if !settings.scaffold_only {
        report.prepared = prepare(&report.root, tools, settings.offline)?;
    }
    Ok(report)
}

fn prepare(root: &Path, tools: ToolPaths, offline: bool) -> Result<bool> {
    let mut project = manifest::read(root)?;
    project.settings.cli = tools;
    for tool in
        std::iter::once(Tool::Conan).chain(project.backends.iter().map(|backend| match backend {
            Backend::Xmake => Tool::Xmake,
            Backend::Bazel => Tool::Bazel,
        }))
    {
        let tool = project
            .settings
            .tool(tool, root)
            .expect("a builder has a default");
        if crate::process::find_executable(tool.value.as_os_str(), root).is_err()
            && tool.is_default()
        {
            return Ok(false);
        }
    }
    if root.join("conan.lock").is_file()
        && (!project.backends.contains(&Backend::Bazel) || root.join("MODULE.bazel.lock").is_file())
    {
        return Ok(true);
    }
    for backend in project.backends.clone() {
        let mut options = crate::build::Options::default();
        options.backend = Some(backend);
        options.offline = offline;
        crate::build::execute(
            root,
            &mut project,
            crate::build::Command::Configure(options),
        )?;
    }
    Ok(true)
}

fn create(
    start: &Path,
    settings: &Settings,
    mode: Option<bool>,
    initialize: bool,
    also_backend: &[Backend],
) -> Result<Report> {
    if settings
        .cppstd
        .is_some_and(|standard| !matches!(standard, 20 | 23))
    {
        return Err("--cppstd must be 20 or 23".into());
    }
    let requested = settings
        .path
        .as_deref()
        .map_or_else(|| start.to_owned(), |path| start.join(path));
    if initialize {
        fs::create_dir_all(&requested)?;
    }
    let root = dunce::canonicalize(requested)?;
    let has_lua = root.join("almond.lua").try_exists()?;
    let has_toml = root.join("almond.toml").try_exists()?;
    if has_lua && has_toml {
        return Err(
            "workspace contains both almond.lua and almond.toml; choose one active manifest".into(),
        );
    }
    if has_lua || has_toml {
        let current = manifest::read(&root)?;
        let format = if current.legacy.is_some() {
            ManifestFormat::Toml
        } else {
            ManifestFormat::Lua
        };
        let kind = if current.native {
            current.native_kind.as_deref().map(|kind| {
                if kind == "library" {
                    Kind::Library
                } else {
                    Kind::App
                }
            })
        } else {
            current
                .package
                .as_ref()
                .and_then(|package| current.targets.get(&package.main_target))
                .map(|target| {
                    if target.kind == Some(crate::model::TargetKind::Executable) {
                        Kind::App
                    } else {
                        Kind::Library
                    }
                })
        };
        if settings
            .name
            .as_ref()
            .is_some_and(|name| *name != current.name)
            || mode.is_some_and(|native| native != current.native)
            || settings
                .cppstd
                .is_some_and(|standard| standard != current.cppstd)
            || settings
                .backend
                .is_some_and(|backend| backend != current.backend)
            || settings
                .kind
                .is_some_and(|requested| kind != Some(requested))
            || settings
                .manifest_format
                .is_some_and(|requested| requested != format)
            || also_backend
                .iter()
                .any(|backend| !current.backends.contains(backend))
        {
            return Err(format!("existing {} differs from the requested settings; use the explicit project migration for a format change", format.file()).into());
        }
        return Ok(Report {
            manifest: root.join(format.file()),
            root,
            project: current.name,
            native: current.native,
            created: Vec::new(),
            prepared: false,
        });
    }
    let name = settings.name.clone().unwrap_or_else(|| default_name(&root));
    manifest::identifier(&name)?;
    let format = settings.manifest_format.unwrap_or(ManifestFormat::Lua);
    let manifest = root.join(format.file());
    let cppstd = settings.cppstd.unwrap_or(20);
    let native = mode.unwrap_or(false);
    let kind = settings.kind.unwrap_or(Kind::App);
    let backend = settings.backend.unwrap_or_else(|| {
        if !initialize && !root.join("xmake.lua").is_file() && root.join("MODULE.bazel").is_file() {
            Backend::Bazel
        } else {
            Backend::Xmake
        }
    });
    if initialize {
        for path in [
            "conanfile.py",
            "conanfile.txt",
            "xmake.lua",
            "MODULE.bazel",
            "BUILD.bazel",
            "BUILD",
            "WORKSPACE",
            "WORKSPACE.bazel",
            ".almond/generated.json",
        ] {
            if root.join(path).symlink_metadata().is_ok() {
                return Err(
                    format!("project file already exists: {path}; use project adopt").into(),
                );
            }
        }
    } else {
        if !root.join("conanfile.py").is_file() && !root.join("conanfile.txt").is_file() {
            return Err("native adoption needs an existing conanfile.py or conanfile.txt".into());
        }
        match backend {
            Backend::Xmake if !root.join("xmake.lua").is_file() => {
                return Err("native adoption needs an existing xmake.lua".into());
            }
            Backend::Bazel
                if !root.join("MODULE.bazel").is_file()
                    || !(root.join("BUILD.bazel").is_file() || root.join("BUILD").is_file()) =>
            {
                return Err(
                    "native Bazel adoption needs MODULE.bazel and a root BUILD file".into(),
                );
            }
            _ => {}
        }
    }
    let mut files = BTreeMap::new();
    let mut backends = vec![backend];
    for &additional in also_backend {
        if !backends.contains(&additional) {
            backends.push(additional);
        }
    }
    let backend_name = backend_name_of(backend);
    let backends = backends
        .into_iter()
        .map(|value| format!("{:?}", backend_name_of(value)))
        .collect::<Vec<_>>()
        .join(", ");
    let mut lua =
        format!("workspace \"{name}\"\n    backend \"{backend_name}\"\n    cppstd({cppstd})\n",);
    if !also_backend.is_empty() {
        lua.push_str(&format!("    backends {{ {backends} }}\n"));
    }
    let kind_name = match kind {
        Kind::App => "app",
        Kind::Library => "library",
    };
    let mut toml =
        format!("[project]\nname = \"{name}\"\nbackend = \"{backend_name}\"\ncppstd = {cppstd}\n");
    if native {
        lua.push_str("    native()\n");
        lua.push_str(&format!("    nativekind \"{kind_name}\"\n"));
        toml.push_str(&format!("kind = \"{kind_name}\"\n"));
    } else {
        lua.push_str(&format!("    package {{ version = \"0.1.0\", main_target = \"{name}\", components = {{ \"{name}\" }} }}\n"));
        toml.insert_str(0, "schema = 2\n\n");
        toml.push_str(&format!("backends = [{backends}]\n\n[package]\nname = \"{name}\"\nversion = \"0.1.0\"\nbackend = \"{backend_name}\"\nmain_target = \"{name}\"\ncomponents = [\"{name}\"]\n"));
    }
    lua.push_str("\nprofile \"debug\"\nprofile \"release\"\nprofile \"release-debug-info\"\n");
    toml.push_str("\n[profiles.debug]\nmode = \"debug\"\n\n[profiles.release]\nmode = \"release\"\n\n[profiles.release-debug-info]\nmode = \"release-debug-info\"\n");
    if initialize {
        source_files(&name, kind, &mut files);
        if native {
            match backend {
                Backend::Xmake => native_files(&name, kind, &mut files),
                Backend::Bazel => native_bazel_files(&name, kind, &mut files),
            }
        } else {
            lua.push_str(&format!("\nproject \"{name}\"\n"));
            toml.push_str(&format!("\n[targets.\"{name}\"]\n"));
            match kind {
                Kind::App => {
                    lua.push_str("    kind \"executable\"\n    files { \"src/main.cpp\" }\n");
                    toml.push_str("kind = \"executable\"\nsources = [\"src/main.cpp\"]\n");
                }
                Kind::Library => {
                    lua.push_str("    kind \"static\"\n    files { \"src/library.cpp\" }\n    headers { \"include/library.hpp\" }\n    publicincludedirs { \"include\" }\n");
                    toml.push_str("kind = \"static\"\nsources = [\"src/library.cpp\"]\nheaders = [\"include/library.hpp\"]\npublic_includes = [\"include\"]\n");
                }
            }
        }
        if !root.join(".gitignore").try_exists()? {
            files.insert(
                ".gitignore",
                include_str!("../../../resources/templates/gitignore.in")
                    .replace("@LOCAL_CONFIG_RULE@", "/almond.local.toml")
                    .replace("@PROJECT_NAME@", &name),
            );
        }
    }
    for path in files.keys() {
        if root.join(path).symlink_metadata().is_ok() {
            return Err(format!("project file already exists: {path}").into());
        }
    }
    let mut created = Vec::<(&str, String)>::new();
    let declaration = match format {
        ManifestFormat::Lua => manifest::style::premake_region(lua),
        ManifestFormat::Toml => toml,
    };
    let publication = files
        .into_iter()
        .chain([(format.file(), declaration)])
        .try_for_each(|(path, bytes)| -> Result<()> {
            let destination = root.join(path);
            let directory = workspace_directory(
                &root,
                destination.parent().ok_or("invalid project destination")?,
            )?;
            let mut candidate = tempfile::NamedTempFile::new_in(&directory)?;
            candidate.write_all(bytes.as_bytes())?;
            candidate.persist_noclobber(destination)?;
            created.push((path, bytes));
            Ok(())
        });
    if let Err(error) = publication {
        for (path, expected) in &created {
            let destination = root.join(path);
            if fs::read(&destination).is_ok_and(|bytes| bytes == expected.as_bytes()) {
                fs::remove_file(destination)?;
            }
        }
        return Err(error);
    }
    Ok(Report {
        created: created
            .into_iter()
            .map(|(path, _)| root.join(path))
            .collect(),
        root,
        manifest,
        project: name,
        native,
        prepared: false,
    })
}

fn backend_name_of(backend: Backend) -> &'static str {
    match backend {
        Backend::Xmake => "xmake",
        Backend::Bazel => "bazel",
    }
}

fn native_bazel_files(name: &str, kind: Kind, files: &mut BTreeMap<&'static str, String>) {
    use crate::bazel::managed::{PLATFORMS, RULES};
    let mut module = name.to_ascii_lowercase().replace(['-', '.'], "_");
    if !module
        .as_bytes()
        .first()
        .is_some_and(u8::is_ascii_lowercase)
    {
        module.insert_str(0, "almond_");
    }
    files.insert(
        "MODULE.bazel",
        format!("module(name = \"{module}\", version = \"0.1.0\")\n{RULES}"),
    );
    let (rule, package_type, fields) = match kind {
        Kind::App => ("cc_binary", "application", "srcs = [\"src/main.cpp\"],"),
        Kind::Library => (
            "cc_library",
            "static-library",
            "srcs = [\"src/library.cpp\"],\n    hdrs = [\"include/library.hpp\"],\n    includes = [\"include\"],",
        ),
    };
    files.insert("BUILD.bazel", format!("load(\"@rules_cc//cc:{rule}.bzl\", \"{rule}\")\n{PLATFORMS}\n{rule}(\n    name = \"{name}\",\n    {fields}\n    visibility = [\"//visibility:public\"],\n)\n"));
    files.insert(".bazelignore", "build\n".to_owned());
    files.insert(
        "conanfile.py",
        include_str!("../../../resources/templates/conanfile.py.in")
            .replace("@PROJECT_NAME@", name)
            .replace("@PACKAGE_TYPE@", package_type)
            .replace("@INTEGRATION_REFERENCE@", "almond-build/0.1.0")
            .replace("@RECIPE_LAYOUT@", "        pass")
            .replace(
                "@RECIPE_GENERATE@",
                "        integration.AlmondBazelDeps(self).generate()",
            )
            .replace("@RECIPE_BUILD@", ""),
    );
    files.insert(
        "almond-requires.json",
        "{\"host\": [], \"build\": []}\n".into(),
    );
}

fn default_name(path: &Path) -> String {
    let name: String = path
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or("almond-project")
        .chars()
        .map(|ch| {
            if ch.is_ascii_alphanumeric() || matches!(ch, '-' | '_' | '.') {
                ch.to_ascii_lowercase()
            } else {
                '-'
            }
        })
        .collect();
    let trimmed = name.trim_matches(['-', '.']);
    if trimmed.is_empty() {
        "almond-project".into()
    } else {
        trimmed.to_owned()
    }
}

fn source_files(name: &str, kind: Kind, files: &mut BTreeMap<&'static str, String>) {
    match kind {
        Kind::App => {
            files.insert(
                "src/main.cpp",
                include_str!("../../../resources/templates/main.cpp.in")
                    .replace("@PROJECT_NAME@", name),
            );
        }
        Kind::Library => {
            files.insert(
                "include/library.hpp",
                "#pragma once\n\nint almond_library_version();\n".into(),
            );
            files.insert(
                "src/library.cpp",
                "#include \"library.hpp\"\n\nint almond_library_version() { return 1; }\n".into(),
            );
        }
    }
}

fn native_files(name: &str, kind: Kind, files: &mut BTreeMap<&'static str, String>) {
    let (xmake_kind, package_type, headers) = match kind {
        Kind::App => ("binary", "application", ""),
        Kind::Library => (
            "static",
            "static-library",
            "add_includedirs(\"include\", {public = true})\nadd_headerfiles(\"include/*.hpp\")",
        ),
    };
    files.insert(
        "xmake.lua",
        include_str!("../../../resources/templates/xmake.lua.in")
            .replace("@PROJECT_NAME@", name)
            .replace("@XMAKE_KIND@", xmake_kind)
            .replace("@XMAKE_HEADERS@", headers)
            .replace("@XMAKE_TEST@", ""),
    );
    files.insert("conanfile.py", include_str!("../../../resources/templates/conanfile.py.in")
        .replace("@PROJECT_NAME@", name).replace("@PACKAGE_TYPE@", package_type)
        .replace("@INTEGRATION_REFERENCE@", "almond-build/0.1.0")
        .replace("@RECIPE_LAYOUT@", "        self.python_requires[\"almond-build\"].module.xmake_layout(self)")
        .replace("@RECIPE_GENERATE@", "        integration.XmakeToolchain(self).generate()\n        integration.XmakeDeps(self).generate()")
        .replace("@RECIPE_BUILD@", &native_xmake_package(name, kind)));
    files.insert(
        "almond-components.lua",
        "-- Register native targets and components here.\n".into(),
    );
    files.insert(
        "almond-requires.json",
        "{\"host\": [], \"build\": []}\n".into(),
    );
}

fn native_xmake_package(name: &str, kind: Kind) -> String {
    let info = match kind {
        Kind::App => {
            "self.cpp_info.includedirs = []\n        self.cpp_info.libdirs = []".to_owned()
        }
        Kind::Library => format!("self.cpp_info.libs = [\"{name}\"]"),
    };
    format!(
        "\n    def build(self):\n        builder = self.python_requires[\"almond-build\"].module.Xmake(self)\n        builder.configure()\n        builder.build(\"{name}\")\n\n    def package(self):\n        self.python_requires[\"almond-build\"].module.Xmake(self).install()\n\n    def package_info(self):\n        {info}\n"
    )
}
