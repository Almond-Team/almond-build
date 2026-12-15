use crate::bazel::{self, Bazel, Rule};
use crate::build;
use crate::conan::{Conan, PreparedConan};
use crate::model::{Backend, ProjectSpec, Visibility};
use crate::process::Cancellation;
use crate::storage::workspace_directory;
use crate::xmake::{NativeTarget, Xmake};
use clap::{Args, Subcommand, ValueEnum};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::fmt::Write;
use std::path::Path;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

pub mod bzlmod;
pub mod catalog;
pub mod review;

#[derive(Subcommand)]
pub enum Command {
    /// Resolve and display the selected dependency graph.
    Graph(Options),
    /// List direct Conan requirements resolved for a profile.
    List(Inspection),
    /// Check whether binaries for a locked Conan graph are available.
    Check(Inspection),
    /// Show qualified libraries and tools from the packaged catalog.
    Catalog(catalog::Options),
    /// Manage remotes in the selected workspace's Conan home.
    Remote {
        #[command(subcommand)]
        action: Remote,
    },
    /// Inspect or review Conan package options.
    Options {
        #[command(subcommand)]
        action: review::PackageOptions,
    },
    /// Prepare a backend and its dependency metadata from the active lock.
    Sync(build::Options),
    /// Explain how a package, Conan component or system library is reached.
    Why {
        /// Package name, reference, package::component, or system library.
        query: String,
        #[command(flatten)]
        options: Options,
    },
    /// Preview or apply a reviewed Conan lock.
    Lock {
        #[command(subcommand)]
        action: review::Lock,
    },
    /// Check or review the Bazel module lock.
    Bzlmod {
        #[command(subcommand)]
        action: bzlmod::Command,
    },
    /// Preview adding a Conan requirement.
    Add(review::Add),
    /// Preview removing a Conan requirement.
    Remove(review::Remove),
    /// Preview refreshing a locked package or all packages.
    Update(review::Update),
    /// Inspect or synchronize vendored Conan packages.
    Vendor {
        #[command(subcommand)]
        action: crate::conan::sources::Vendor,
    },
    /// Inspect or control workspace Conan editables.
    Editable {
        #[command(subcommand)]
        action: crate::conan::sources::Editable,
    },
}

#[derive(Args)]
pub struct Inspection {
    #[arg(long)]
    profile: Option<String>,
    #[arg(long)]
    backend: Option<Backend>,
    #[arg(long, conflicts_with = "remote")]
    offline: bool,
    /// Override the workspace's default Conan remote for this resolution.
    #[arg(long)]
    remote: Option<String>,
}

#[derive(Subcommand)]
pub enum Remote {
    /// List remotes registered in the workspace.
    List,
    /// Register the named Conan remote URL.
    Add { name: String, url: String },
    /// Authenticate with Conan's credential environment.
    Login { name: String },
}

#[derive(Args)]
pub struct Options {
    /// Select the build profile used for Conan resolution.
    #[arg(long)]
    profile: Option<String>,
    /// Resolve target metadata with this workspace backend.
    #[arg(long)]
    backend: Option<Backend>,
    /// Use the local Conan cache.
    #[arg(long)]
    offline: bool,
    /// Let Conan build missing packages.
    #[arg(long)]
    build_missing: bool,
    /// Select the graph representation embedded in the result.
    #[arg(long, default_value = "tree")]
    view: View,
}

#[derive(Clone, Copy, ValueEnum)]
enum View {
    Tree,
    Json,
    Dot,
}

#[derive(Default, Serialize)]
pub struct DependencyGraph {
    pub nodes: BTreeMap<String, DependencyNode>,
    pub edges: Vec<DependencyEdge>,
}

#[derive(Serialize)]
pub struct DependencyNode {
    pub name: String,
    pub reference: Option<String>,
    pub kind: &'static str,
    pub context: Option<String>,
    pub recipe: Option<String>,
    pub components: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub conan: Option<ConanIdentity>,
}

#[derive(Serialize)]
pub struct ConanIdentity {
    pub version: Option<String>,
    pub recipe_revision: Option<String>,
    pub package_id: Option<String>,
    pub package_revision: Option<String>,
    pub vendor: bool,
    pub editable: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub workspace_source: Option<std::path::PathBuf>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub git_revision: Option<String>,
}

#[derive(Serialize)]
pub struct DependencyEdge {
    from: String,
    to: String,
    relation: &'static str,
    pub direct: Option<bool>,
    pub headers: Option<bool>,
    pub libs: Option<bool>,
    pub runtime: Option<bool>,
    binding: Option<String>,
}

impl DependencyEdge {
    pub fn plain(from: String, to: String, relation: &'static str) -> Self {
        Self {
            from,
            to,
            relation,
            direct: None,
            headers: None,
            libs: None,
            runtime: None,
            binding: None,
        }
    }
}

#[derive(Serialize)]
pub struct Report {
    profile: String,
    query: Option<String>,
    paths: Vec<Vec<String>>,
    graph: DependencyGraph,
    #[serde(skip_serializing_if = "Option::is_none")]
    view: Option<String>,
    target_source: &'static str,
    conan: PreparedConan,
}

pub fn execute(
    root: &Path,
    mut project: ProjectSpec,
    command: Command,
) -> Result<serde_json::Value> {
    match command {
        Command::Graph(options) => Ok(serde_json::to_value(graph(root, project, None, options)?)?),
        Command::List(options) => inspect(root, project, options, false),
        Command::Check(options) => inspect(root, project, options, true),
        Command::Catalog(options) => catalog::execute(options),
        Command::Remote { action } => sources(root, &project, |conan| remote(&conan, action)),
        Command::Options {
            action: review::PackageOptions::Show,
        } => Ok(serde_json::to_value(project.dependencies.options)?),
        Command::Sync(options) => Ok(serde_json::to_value(build::execute(
            root,
            &mut project,
            build::Command::Configure(options),
        )?)?),
        Command::Why { query, options } => Ok(serde_json::to_value(graph(
            root,
            project,
            Some(query),
            options,
        )?)?),
        Command::Bzlmod { action } => bzlmod::execute(root, &project, action),
        Command::Vendor {
            action:
                action @ (crate::conan::sources::Vendor::List
                | crate::conan::sources::Vendor::Sync { .. }),
        } => sources(root, &project, |conan| conan.vendor(action)),
        Command::Editable {
            action:
                action @ (crate::conan::sources::Editable::Status { .. }
                | crate::conan::sources::Editable::Sync(_)
                | crate::conan::sources::Editable::Enable(_)
                | crate::conan::sources::Editable::Disable(_)),
        } => sources(root, &project, |conan| conan.editable(action)),
        action => review::execute(root, project, action),
    }
}

fn inspect(
    root: &Path,
    mut project: ProjectSpec,
    options: Inspection,
    check: bool,
) -> Result<serde_json::Value> {
    use serde_json::{Value, json};
    project.backend = options.backend.unwrap_or(project.backend);
    if let Some(remote) = options.remote {
        project.settings.remote_override = Some(remote);
    }
    let (name, _) = project.profile(options.profile.as_deref())?;
    let cancellation = Cancellation::from_console()?;
    let _guard = build::workspace_lock(root, &cancellation)?;
    let stage = workspace_directory(root, Path::new("build/almond/dependency-inspection"))?;
    let conan = Conan::new(
        root,
        &stage,
        options.offline,
        &project.settings,
        &cancellation,
    )?;
    let (graph, graph_path) = conan.inspect_graph(&project, name)?;
    let nodes = graph["graph"]["nodes"]
        .as_object()
        .ok_or("missing Conan graph nodes")?;
    if check {
        let missing: Vec<_> = nodes
            .values()
            .filter(|node| {
                matches!(
                    node["binary"].as_str(),
                    Some("Missing" | "Invalid" | "Build")
                )
            })
            .filter_map(|node| node["ref"].as_str())
            .collect();
        if !missing.is_empty() {
            return Err(format!(
                "missing Conan binaries: {}; graph: {}",
                missing.join(", "),
                graph_path.display()
            )
            .into());
        }
        return Ok(json!({"available":true, "missing":missing, "graph":graph_path,"profile":name}));
    }
    let consumer = nodes
        .values()
        .find(|node| node["recipe"].as_str() == Some("Consumer"))
        .ok_or("missing Conan consumer")?;
    let requirements: Vec<&Value> = consumer["dependencies"]
        .as_object()
        .into_iter()
        .flat_map(|edges| edges.values())
        .filter(|edge| edge["direct"].as_bool() == Some(true))
        .collect();
    Ok(json!({"requirements":requirements, "graph":graph_path,"profile":name}))
}

fn remote(conan: &Conan<'_>, action: Remote) -> Result<serde_json::Value> {
    let output = match action {
        Remote::List => conan.run(["remote", "list", "--format=json"], "conan-remote-list-")?,
        Remote::Add { name, url } => {
            validate_remote_name(&name)?;
            conan.run(["remote", "add", &name, &url], "conan-remote-add-")?;
            conan.run(["remote", "list", "--format=json"], "conan-remote-list-")?
        }
        Remote::Login { name } => {
            validate_remote_name(&name)?;
            conan.run(
                [
                    "remote",
                    "auth",
                    &name,
                    "--strict",
                    "--force",
                    "--format=json",
                ],
                "conan-remote-auth-",
            )?
        }
    };
    Ok(serde_json::from_slice(&std::fs::read(output.stdout)?)?)
}

fn validate_remote_name(name: &str) -> Result<()> {
    if name.is_empty()
        || !name
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.'))
        || name.starts_with('-')
    {
        return Err(format!("invalid Conan remote name {name:?}").into());
    }
    Ok(())
}

fn sources(
    root: &Path,
    project: &ProjectSpec,
    action: impl FnOnce(Conan<'_>) -> Result<serde_json::Value>,
) -> Result<serde_json::Value> {
    let cancellation = Cancellation::from_console()?;
    let _lock = build::workspace_lock(root, &cancellation)?;
    let directory = workspace_directory(root, Path::new("build/almond/dependency-review"))?;
    let conan = Conan::new(root, &directory, true, &project.settings, &cancellation)?;
    action(conan)
}

fn graph(
    root: &Path,
    mut project: ProjectSpec,
    query: Option<String>,
    options: Options,
) -> Result<Report> {
    project.backend = options.backend.unwrap_or(project.backend);
    let profile = project.profile(options.profile.as_deref())?.0;
    let settings = project.resolve(Some(profile), project.backend, &BTreeMap::new())?;
    if project.backend == Backend::Bazel && !project.native {
        bazel::managed::validate(&settings)?;
    }
    let cancellation = Cancellation::from_console()?;
    let _lock = build::workspace_lock(root, &cancellation)?;
    let stage = workspace_directory(root, &build::stage_for(root, &project, profile)?)?;
    let conan = Conan::new(
        root,
        &stage,
        options.offline,
        &project.settings,
        &cancellation,
    )?;
    let (resolved, mut conan, clang) = conan.prepare(&project, profile, options.build_missing)?;
    let mut graph = resolved.describe();
    let sources = crate::conan::sources::snapshot(root)?;
    for node in graph.nodes.values_mut() {
        let Some((identity, reference)) = node.conan.as_mut().zip(node.reference.as_deref()) else {
            continue;
        };
        let reference = reference.split('%').next().unwrap_or(reference);
        if let Some(source) = sources
            .vendors
            .get(&node.name)
            .filter(|source| source.reference == reference)
        {
            identity.vendor = true;
            identity.workspace_source = Some(source.path.clone());
        }
        if identity.editable
            && let Some(path) = sources
                .editables
                .get(reference.split('#').next().unwrap_or(reference))
        {
            identity.workspace_source = Some(path.clone());
            identity.git_revision = crate::conan::sources::gitlink(root, path, &cancellation).ok();
        }
    }
    graph
        .nodes
        .insert("workspace".into(), virtual_node(&project.name, "workspace"));
    let target_source = match project.backend {
        Backend::Xmake => {
            let xmake = Xmake::new(
                root,
                &stage,
                conan.metadata.as_deref(),
                clang.as_ref(),
                &project.settings,
                &cancellation,
                None,
            )?;
            xmake.prepare(&project, &settings, &resolved, &mut conan, Vec::new())?;
            if project.native {
                native_edges(&mut graph, &xmake.targets()?);
                "xmake-configured"
            } else {
                managed_edges(&mut graph, &settings);
                "lua-declarations"
            }
        }
        Backend::Bazel => {
            let mut runner = Bazel::new(
                root,
                &stage,
                &project.settings,
                settings.configuration,
                options.offline,
                &cancellation,
            )?;
            if project.native {
                runner.set_packages(&conan, &resolved)?;
                let query = format!("deps({})", bazel::CPP_RULES);
                bazel_edges(&mut graph, &runner.rules(&query)?);
                "bazel-configured"
            } else {
                let candidate = bazel::managed::stage(
                    root,
                    &stage,
                    &project,
                    &settings,
                    &resolved,
                    &mut runner,
                )?;
                runner.execute("configure", None, Vec::new())?;
                candidate.commit(&runner, &project, &settings, &mut conan)?;
                managed_edges(&mut graph, &settings);
                "lua-declarations"
            }
        }
    };
    let paths = query
        .as_deref()
        .map(|query| dependency_paths(&graph, query))
        .transpose()?
        .unwrap_or_default();
    let view = match options.view {
        View::Tree => Some(tree(&graph, &paths)?),
        View::Dot => Some(dot(&graph, &paths)?),
        View::Json => None,
    };
    Ok(Report {
        profile: profile.to_owned(),
        query,
        paths,
        graph,
        view,
        target_source,
        conan,
    })
}

fn virtual_node(name: &str, kind: &'static str) -> DependencyNode {
    DependencyNode {
        name: name.to_owned(),
        reference: None,
        kind,
        context: None,
        recipe: None,
        components: Vec::new(),
        conan: None,
    }
}

fn managed_edges(graph: &mut DependencyGraph, project: &crate::model::ResolvedProject<'_>) {
    for (name, target) in &project.targets {
        add_target_edges(
            graph,
            name,
            &target.fields.edges().cloned().collect::<Vec<_>>(),
            &target.fields.syslinks,
        );
    }
    for requirement in &project.dependencies.host {
        let Some((package, _)) = requirement.reference.split_once('/') else {
            continue;
        };
        let Some((id, _)) = graph
            .nodes
            .iter()
            .find(|(_, node)| node.name == package && node.context.as_deref() == Some("host"))
        else {
            continue;
        };
        for binding in &requirement.bindings {
            let visibility = match binding.visibility {
                Visibility::Public => "public",
                Visibility::Private => "private",
            };
            let mut edge =
                DependencyEdge::plain(format!("target:{}", binding.target), id.clone(), visibility);
            edge.binding = Some(binding.component.clone());
            graph.edges.push(edge);
        }
    }
}

fn native_edges(graph: &mut DependencyGraph, targets: &[NativeTarget]) {
    for row in targets {
        add_target_edges(graph, &row.name, &row.dependencies, &row.system_links);
        for selector in &row.conan_components {
            let Some((package, component)) = selector.split_once("::") else {
                continue;
            };
            if let Some((id, _)) = graph
                .nodes
                .iter()
                .find(|(_, node)| node.name == package && node.context.as_deref() == Some("host"))
            {
                let mut edge = DependencyEdge::plain(
                    format!("target:{}", row.name),
                    id.clone(),
                    "uses-component",
                );
                edge.binding = Some(component.to_owned());
                graph.edges.push(edge);
            }
        }
    }
}

fn bazel_edges(graph: &mut DependencyGraph, targets: &[Rule]) {
    let known: BTreeSet<_> = targets.iter().map(|rule| rule.label.as_str()).collect();
    let mut recorded = BTreeSet::new();
    for row in targets {
        if !recorded.insert(row.label.as_str()) || !row.label.starts_with("//") {
            continue;
        }
        let dependencies = row
            .inputs
            .iter()
            .filter(|label| known.contains(label.as_str()))
            .cloned()
            .collect::<BTreeSet<_>>();
        let links = row
            .link_options
            .iter()
            .filter_map(|link| {
                let name = link
                    .strip_suffix(".lib")
                    .or_else(|| link.strip_prefix("-l"))?;
                (!name.is_empty()
                    && name
                        .bytes()
                        .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-')))
                .then(|| name.to_owned())
            })
            .collect::<Vec<_>>();
        add_target_edges(
            graph,
            &row.label,
            &dependencies.iter().cloned().collect::<Vec<_>>(),
            &links,
        );
    }
}

fn add_target_edges(
    graph: &mut DependencyGraph,
    name: &str,
    dependencies: &[String],
    system: &[String],
) {
    let id = format!("target:{name}");
    graph.nodes.insert(id.clone(), virtual_node(name, "target"));
    graph.edges.push(DependencyEdge::plain(
        "workspace".into(),
        id.clone(),
        "declares",
    ));
    for dependency in dependencies {
        let dependency_id = format!("target:{dependency}");
        graph.nodes.entry(dependency_id.clone()).or_insert_with(|| {
            let kind = if dependency.starts_with('@') {
                "bazel-external"
            } else {
                "unreported-target"
            };
            virtual_node(dependency, kind)
        });
        graph
            .edges
            .push(DependencyEdge::plain(id.clone(), dependency_id, "target"));
    }
    for library in system {
        let key = format!("system:{library}");
        graph
            .nodes
            .entry(key.clone())
            .or_insert_with(|| virtual_node(library, "system"));
        graph
            .edges
            .push(DependencyEdge::plain(id.clone(), key, "links"));
    }
}

fn dependency_paths(graph: &DependencyGraph, query: &str) -> Result<Vec<Vec<String>>> {
    let matches: BTreeSet<&str> = graph
        .nodes
        .iter()
        .filter(|(_, node)| {
            node.name == query
                || node
                    .reference
                    .as_deref()
                    .is_some_and(|reference| reference.split('#').next() == Some(query))
                || query.split_once("::").is_some_and(|(package, component)| {
                    package == node.name && node.components.iter().any(|name| name == component)
                })
        })
        .map(|(id, _)| id.as_str())
        .collect();
    if matches.is_empty() {
        return Err(format!("dependency {query:?} was not resolved for this workspace").into());
    }
    let edges = adjacency(graph);
    let roots = edges.get("workspace").cloned().unwrap_or_default();
    let mut paths = Vec::new();
    for root in roots {
        let mut previous = BTreeMap::from([(root.to.as_str(), "workspace")]);
        let mut queue = VecDeque::from([root.to.as_str()]);
        while let Some(node) = queue.pop_front() {
            if matches.contains(node) {
                let mut path = vec![node];
                while let Some(&parent) = previous.get(path.last().unwrap()) {
                    path.push(parent);
                }
                paths.push(path.into_iter().rev().map(str::to_owned).collect());
            }
            for edge in edges.get(node).into_iter().flatten() {
                if !previous.contains_key(edge.to.as_str()) && edge.to != "workspace" {
                    previous.insert(&edge.to, node);
                    queue.push_back(&edge.to);
                }
            }
        }
    }
    if paths.is_empty() {
        return Err(format!("dependency {query:?} has no path from the workspace").into());
    }
    Ok(paths)
}

fn adjacency(graph: &DependencyGraph) -> BTreeMap<&str, Vec<&DependencyEdge>> {
    let mut edges = BTreeMap::<&str, Vec<_>>::new();
    for edge in &graph.edges {
        edges.entry(&edge.from).or_default().push(edge);
    }
    edges
}

fn tree(graph: &DependencyGraph, paths: &[Vec<String>]) -> Result<String> {
    let mut out = String::new();
    if !paths.is_empty() {
        for path in paths {
            writeln!(
                out,
                "{}",
                path.iter()
                    .map(|id| graph.nodes[id].name.as_str())
                    .collect::<Vec<_>>()
                    .join(" -> ")
            )?;
        }
        return Ok(out);
    }
    let edges = adjacency(graph);
    let mut seen = BTreeSet::new();
    let mut stack = vec![("workspace", 0, "")];
    while let Some((id, depth, relation)) = stack.pop() {
        let row = &graph.nodes[id];
        let indent = "  ".repeat(depth);
        if !seen.insert(id) {
            writeln!(out, "{indent}{} (already listed)", row.name)?;
            continue;
        }
        let detail = row.context.as_deref().unwrap_or(relation);
        if detail.is_empty() {
            writeln!(out, "{indent}{}", row.name)?;
        } else {
            writeln!(out, "{indent}{} [{detail}]", row.name)?;
        }
        for next in edges.get(id).into_iter().flatten().rev() {
            stack.push((&next.to, depth + 1, next.relation));
        }
    }
    Ok(out)
}

fn dot(graph: &DependencyGraph, paths: &[Vec<String>]) -> Result<String> {
    let selected: BTreeSet<&str> = paths
        .iter()
        .flat_map(|path| path.iter().map(String::as_str))
        .collect();
    let include = |id: &str| selected.is_empty() || selected.contains(id);
    let mut out = String::from("digraph almond {\n");
    for (id, node) in graph.nodes.iter().filter(|(id, _)| include(id)) {
        writeln!(
            out,
            "  {} [label={}];",
            serde_json::to_string(id)?,
            serde_json::to_string(&node.name)?
        )?;
    }
    for edge in graph
        .edges
        .iter()
        .filter(|edge| include(&edge.from) && include(&edge.to))
    {
        writeln!(
            out,
            "  {} -> {} [label={}];",
            serde_json::to_string(&edge.from)?,
            serde_json::to_string(&edge.to)?,
            serde_json::to_string(edge.relation)?
        )?;
    }
    out.push_str("}\n");
    Ok(out)
}
