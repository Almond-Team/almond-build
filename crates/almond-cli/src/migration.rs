mod render;

use crate::build::workspace_lock;
use crate::manifest::{evaluate_source, project_guid, read_legacy};
use crate::model::ProjectSpec;
use crate::process::Cancellation;
use crate::settings;
use crate::storage::{workspace_directory, write_if_changed};
use clap::Subcommand;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const DIRECTORY: &str = "build/almond/migrations";
const BASELINE: &[&str] = &[
    "almond.toml",
    "almond.local.toml",
    "conan.lock",
    "MODULE.bazel.lock",
    "almond-requires.json",
    ".almond/generated.json",
];
const CPP_PROJECT: &str = "Project(\"{8BC9CEB8-8B4A-11D0-8D11-00A0C91BC942}\")";

#[derive(Subcommand)]
pub enum Command {
    /// Validate the old manifest and print the equivalent Lua and its candidate ID.
    Preview {
        /// Previous Visual Studio solution with project GUIDs, relative to the workspace.
        #[arg(long)]
        solution: Option<PathBuf>,
    },
    /// Apply the reviewed candidate while keeping a byte-exact backup.
    Apply {
        /// Full candidate ID returned by preview.
        id: String,
        /// The same previous solution used for the preview.
        #[arg(long)]
        solution: Option<PathBuf>,
    },
    /// Restore the original TOML after checking that the generated Lua is unchanged.
    Rollback {
        /// Candidate ID returned by the successful apply.
        id: String,
    },
}

#[derive(Serialize)]
pub struct Report {
    pub id: String,
    pub status: &'static str,
    pub workspace: PathBuf,
    pub schema: Option<u16>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub backup: Option<PathBuf>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub lua: Option<String>,
    pub inputs: BTreeMap<PathBuf, Option<String>>,
    pub project_guids: BTreeMap<String, String>,
}

#[derive(Deserialize, Serialize)]
struct Plan {
    id: String,
    schema: Option<u16>,
    lua: String,
    inputs: BTreeMap<PathBuf, Option<String>>,
    project_guids: BTreeMap<String, String>,
}

#[derive(Clone, Copy, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum Direction {
    Apply,
    Rollback,
}

#[derive(Deserialize, Serialize)]
struct Pending {
    id: String,
    direction: Direction,
}

pub fn execute(start: &Path, command: Command) -> Result<Report> {
    let root = find_root(start)?;
    let (id, solution, direction) = match command {
        Command::Preview { solution } => {
            let (plan, _) = plan(&root, solution.as_deref())?;
            return Ok(report(&root, plan, "preview", false));
        }
        Command::Apply { id, solution } => (id, solution, Direction::Apply),
        Command::Rollback { id } => (id, None, Direction::Rollback),
    };
    validate_id(&id)?;
    let cancellation = Cancellation::from_console()?;
    let _lock = workspace_lock(&root, &cancellation)?;
    let directory = workspace_directory(&root, Path::new(DIRECTORY))?;
    let journal = directory.join("pending.json");
    let receipts = directory.join(format!("{id}.json"));
    let backup = directory.join(format!("{id}.toml"));
    let plan = if let Some(bytes) = read_regular(&journal)? {
        let pending: Pending = serde_json::from_slice(&bytes)?;
        if pending.id != id || pending.direction != direction {
            let action = if pending.direction == Direction::Apply {
                "apply"
            } else {
                "rollback"
            };
            return Err(format!(
                "resume the interrupted migration with project migrate {action} {}",
                pending.id
            )
            .into());
        }
        read_plan(&receipts, &id)?
    } else {
        let plan = match direction {
            Direction::Apply if active_lua(&root, &receipts, &id)? => {
                return Ok(report(&root, read_plan(&receipts, &id)?, "applied", true));
            }
            Direction::Apply => {
                let (plan, original) = plan(&root, solution.as_deref())?;
                if plan.id != id {
                    return Err(
                        "migration inputs changed; preview the current candidate before applying"
                            .into(),
                    );
                }
                ensure_receipt(&backup, &original)?;
                ensure_receipt(&receipts, &serde_json::to_vec_pretty(&plan)?)?;
                plan
            }
            Direction::Rollback => {
                let plan = read_plan(&receipts, &id)?;
                let state = Active::read(&root)?;
                let original = backup_bytes(&backup, &plan)?;
                if state.toml.as_deref() == Some(original.as_slice()) && state.lua.is_none() {
                    return Ok(report(&root, plan, "rolled-back", true));
                }
                if state.toml.is_some() || state.lua.as_deref() != Some(plan.lua.as_bytes()) {
                    return Err("the active manifests changed after migration; rollback would replace user changes".into());
                }
                plan
            }
        };
        write_if_changed(&journal, &serde_json::to_vec(&Pending { id, direction })?)?;
        plan
    };
    let original = backup_bytes(&backup, &plan)?;
    let state = Active::read(&root)?;
    let lua = plan.lua.as_bytes();
    if state
        .toml
        .as_ref()
        .is_some_and(|active| active != &original)
        || state.lua.as_deref().is_some_and(|active| active != lua)
        || (state.toml.is_some() && state.lua.is_some())
    {
        return Err(
            "cannot resume manifest switch because the active files contain conflicting changes"
                .into(),
        );
    }
    let status = match direction {
        Direction::Apply => {
            if state.toml.is_some() {
                remove_exact(&root.join("almond.toml"), &original)?;
            }
            ensure_receipt(&root.join("almond.lua"), lua)?;
            "applied"
        }
        Direction::Rollback => {
            if state.lua.is_some() {
                remove_exact(&root.join("almond.lua"), lua)?;
            }
            ensure_receipt(&root.join("almond.toml"), &original)?;
            "rolled-back"
        }
    };
    fs::remove_file(journal)?;
    Ok(report(&root, plan, status, true))
}

fn plan(root: &Path, solution: Option<&Path>) -> Result<(Plan, Vec<u8>)> {
    let state = Active::read(root)?;
    if state.lua.is_some() {
        return Err(
            "almond.lua already exists; a migration requires exactly one active almond.toml".into(),
        );
    }
    let original = state.toml.ok_or("no active almond.toml to migrate")?;
    let source = std::str::from_utf8(&original)?;
    let mut project = read_legacy(source).map_err(|error| format!("almond.toml: {error}"))?;
    let legacy = project
        .legacy
        .as_ref()
        .expect("legacy reader records schema");
    if project.native && legacy.managed_requirements {
        return Err("dependencies.managed is not supported by the native Lua migration".into());
    }
    let schema = legacy.schema;
    let mut inputs = BTreeMap::new();
    for path in BASELINE {
        inputs.insert(
            PathBuf::from(path),
            read_regular(&root.join(path))?.map(|data| digest(&data)),
        );
    }
    if inputs[Path::new("almond.toml")].as_deref() != Some(digest(&original).as_str()) {
        return Err("almond.toml changed during preview; retry".into());
    }
    if let Some(local) = read_regular(&root.join("almond.local.toml"))? {
        settings::read_local(std::str::from_utf8(&local)?)
            .map_err(|error| format!("almond.local.toml: {error}"))?;
    }
    if let Some(path) = previous_solution(root, &project, solution)? {
        let contents = read_regular(&path)?.ok_or("previous solution does not exist")?;
        project.project_guids = guids(&contents, &project)?;
        inputs.insert(path.strip_prefix(root)?.to_owned(), Some(digest(&contents)));
    }
    for extension in project.extensions.values() {
        let (source, files) = crate::project_files::extension_paths(root, extension)?;
        for file in std::iter::once(source).chain(files) {
            let bytes = read_regular(&file)?.ok_or("extension input disappeared during preview")?;
            inputs.insert(file.strip_prefix(root)?.to_owned(), Some(digest(&bytes)));
        }
    }
    let lua = render::project(&project)?;
    let generated = evaluate_source(root, Some(&lua))
        .map_err(|error| format!("generated Lua did not pass validation: {error}"))?;
    compare(&project, &generated)?;
    let id = digest(&serde_json::to_vec(&(&inputs, &lua))?);
    let project_guids = project.project_guids;
    Ok((
        Plan {
            id,
            schema,
            lua,
            inputs,
            project_guids,
        },
        original,
    ))
}

fn compare(legacy: &ProjectSpec, lua: &ProjectSpec) -> Result<()> {
    for profile in legacy.profiles.keys() {
        for &backend in &legacy.backends {
            let before = legacy.resolve(Some(profile), backend, &BTreeMap::new())?;
            let after = lua.resolve(Some(profile), backend, &BTreeMap::new())?;
            if serde_json::to_value(before)? != serde_json::to_value(after)? {
                return Err(format!(
                    "generated Lua changes the effective configuration of {profile:?}"
                )
                .into());
            }
        }
    }
    let workspace = |project: &ProjectSpec| {
        serde_json::json!({
            "name": project.name,
            "native_kind": project.native_kind,
            "default": project.default_profile,
            "backend": project.backend,
            "backends": project.backends,
            "options": project.options,
            "package": project.package,
            "extensions": project.extensions,
            "directory": project.solution_directory,
            "launches": project.launches,
            "guids": project.project_guids,
            "tools": project.settings.project,
            "quality": project.settings.quality,
            "xmake": project.settings.xmake,
            "bazel": project.settings.bazel,
            "conan": project.settings.conan,
        })
    };
    if workspace(legacy) != workspace(lua) {
        return Err("generated Lua changes workspace settings".into());
    }
    Ok(())
}

struct Active {
    toml: Option<Vec<u8>>,
    lua: Option<Vec<u8>>,
}

impl Active {
    fn read(root: &Path) -> Result<Self> {
        Ok(Self {
            toml: read_regular(&root.join("almond.toml"))?,
            lua: read_regular(&root.join("almond.lua"))?,
        })
    }
}

fn find_root(start: &Path) -> Result<PathBuf> {
    let start = dunce::canonicalize(start)?;
    start
        .ancestors()
        .find(|ancestor| {
            ancestor.join("almond.toml").is_file()
                || ancestor.join("almond.lua").is_file()
                || ancestor.join(DIRECTORY).join("pending.json").is_file()
        })
        .map(Path::to_owned)
        .ok_or_else(|| "no Almond workspace found to migrate".into())
}

fn previous_solution(
    root: &Path,
    project: &ProjectSpec,
    selected: Option<&Path>,
) -> Result<Option<PathBuf>> {
    let Some(path) = selected else {
        let name = root
            .file_name()
            .and_then(|name| name.to_str())
            .ok_or("workspace name must be UTF-8")?;
        let backend = match project.backend {
            crate::model::Backend::Xmake => "xmake",
            crate::model::Backend::Bazel => "bazel",
        };
        let filename = format!("{name}-{backend}-");
        let export = root.join("build/rider").join(backend);
        let mut candidates = BTreeSet::new();
        let search = [
            project
                .solution_directory
                .as_ref()
                .map(|directory| (root.join(directory), 1)),
            Some((export, 2)),
        ];
        for (directory, depth) in search
            .into_iter()
            .flatten()
            .filter(|(directory, _)| directory.is_dir())
        {
            for entry in walkdir::WalkDir::new(directory)
                .max_depth(depth)
                .follow_root_links(false)
            {
                let entry = entry?;
                if entry.file_type().is_file()
                    && entry
                        .file_name()
                        .to_str()
                        .is_some_and(|name| name.starts_with(&filename) && name.ends_with(".sln"))
                {
                    let path = dunce::canonicalize(entry.path())?;
                    if path.starts_with(root) {
                        candidates.insert(path);
                    }
                }
            }
        }
        return match candidates.len() {
            0 => Ok(None),
            1 => Ok(candidates.pop_first()),
            _ => Err("more than one previous solution exists; select the one to preserve with --solution".into()),
        };
    };
    let path = dunce::canonicalize(root.join(path))?;
    if !path.starts_with(root)
        || !path
            .extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("sln"))
    {
        return Err("the previous solution must be an existing .sln inside the workspace".into());
    }
    Ok(Some(path))
}

fn guids(contents: &[u8], project: &ProjectSpec) -> Result<BTreeMap<String, String>> {
    let text = std::str::from_utf8(contents)?;
    let mut entries = BTreeMap::new();
    let mut seen = BTreeSet::new();
    for line in text.lines().filter(|line| line.starts_with(CPP_PROJECT)) {
        let fields = line
            .strip_prefix(CPP_PROJECT)
            .and_then(|line| line.split_once('=').map(|(_, fields)| fields))
            .ok_or("malformed previous solution project entry")?;
        let pieces = fields.split('"').collect::<Vec<_>>();
        let [_, name, _, _, _, guid, _] = pieces.as_slice() else {
            return Err("malformed previous solution project entry".into());
        };
        if !project.native && !project.targets.contains_key(*name) {
            continue;
        }
        let guid = project_guid(guid)?;
        if !seen.insert(guid.clone()) || entries.insert((*name).to_owned(), guid).is_some() {
            return Err(
                format!("duplicate project identity in previous solution at {name:?}").into(),
            );
        }
    }
    if entries.is_empty() {
        return Err("no C++ projects in the previous solution match this workspace".into());
    }
    Ok(entries)
}

fn active_lua(root: &Path, receipt: &Path, id: &str) -> Result<bool> {
    let state = Active::read(root)?;
    if state.toml.is_none() && state.lua.is_some() && receipt.is_file() {
        let existing = read_plan(receipt, id)?;
        return Ok(state.lua.as_deref() == Some(existing.lua.as_bytes()));
    }
    Ok(false)
}

fn validate_id(id: &str) -> Result<()> {
    if id.len() == 64
        && id
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
    {
        Ok(())
    } else {
        Err("expected the full lowercase migration candidate ID from preview".into())
    }
}

fn read_plan(receipt: &Path, id: &str) -> Result<Plan> {
    let bytes =
        read_regular(receipt)?.ok_or_else(|| format!("no applied migration recorded for {id}"))?;
    let plan: Plan = serde_json::from_slice(&bytes)?;
    if plan.id != id || digest(&serde_json::to_vec(&(&plan.inputs, &plan.lua))?) != id {
        return Err("migration receipt does not match the reviewed candidate".into());
    }
    Ok(plan)
}

fn backup_bytes(path: &Path, plan: &Plan) -> Result<Vec<u8>> {
    let bytes = read_regular(path)?.ok_or("migration TOML backup is missing")?;
    if plan
        .inputs
        .get(Path::new("almond.toml"))
        .and_then(Option::as_deref)
        != Some(digest(&bytes).as_str())
    {
        return Err("migration TOML backup changed".into());
    }
    Ok(bytes)
}

fn read_regular(path: &Path) -> Result<Option<Vec<u8>>> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.file_type().is_file() => Ok(Some(fs::read(path)?)),
        Ok(_) => Err(format!("expected a regular file at {}", path.display()).into()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
    }
}

fn ensure_receipt(path: &Path, contents: &[u8]) -> Result<()> {
    if let Some(existing) = read_regular(path)? {
        return if existing == contents {
            Ok(())
        } else {
            Err(format!("refusing to replace existing {}", path.display()).into())
        };
    }
    let mut file = tempfile::NamedTempFile::new_in(path.parent().ok_or("file has no parent")?)?;
    file.write_all(contents)?;
    file.as_file().sync_all()?;
    file.persist_noclobber(path)?;
    Ok(())
}

fn remove_exact(path: &Path, expected: &[u8]) -> Result<()> {
    if read_regular(path)?.as_deref() != Some(expected) {
        return Err(format!("file changed during manifest switch: {}", path.display()).into());
    }
    fs::remove_file(path)?;
    Ok(())
}

fn digest(contents: &[u8]) -> String {
    blake3::hash(contents).to_hex().to_string()
}

fn report(root: &Path, plan: Plan, status: &'static str, applied: bool) -> Report {
    Report {
        backup: applied.then(|| root.join(DIRECTORY).join(format!("{}.toml", plan.id))),
        id: plan.id,
        status,
        workspace: root.to_owned(),
        schema: plan.schema,
        lua: (!applied).then_some(plan.lua),
        inputs: plan.inputs,
        project_guids: plan.project_guids,
    }
}
