use super::{
    Artifact, IntelliSense, ItemKind, Projection, Result, add_filters, collect_files, identifier,
    path_text,
};
use crate::bazel::{Bazel, CPP_RULES, CompileCommand};
use crate::model::{ProjectSpec, ResolvedProject, TargetKind};
use crate::project_files::resource_kind;
use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};

pub(super) struct Report {
    pub runtime: Vec<PathBuf>,
    pub compile: Vec<CompileCommand>,
    pub generated_headers: GeneratedHeaders,
}

pub(super) type GeneratedHeaders = BTreeMap<String, BTreeMap<PathBuf, BTreeSet<PathBuf>>>;

pub(super) fn collect<'a>(
    root: &Path,
    project: &ProjectSpec,
    resolved: &ResolvedProject<'a>,
    runner: &Bazel<'_>,
    project_directory: &Path,
    rows: &mut Vec<Projection<'a>>,
    database: bool,
) -> Result<Report> {
    let profile = resolved.profile;
    let rules: BTreeMap<_, _> = if project.native {
        runner
            .rules(CPP_RULES)?
            .into_iter()
            .map(|row| (row.label.clone(), row))
            .collect()
    } else {
        BTreeMap::new()
    };
    let mut keys = BTreeMap::new();
    if project.native {
        for (label, metadata) in &rules {
            let kind = match metadata.kind.as_str() {
                "cc_binary" => TargetKind::Executable,
                "cc_test" => TargetKind::Test,
                "cc_shared_library" => TargetKind::Shared,
                "cc_import" => TargetKind::Library,
                _ => TargetKind::Static,
            };
            keys.insert(label.to_owned(), (label.to_owned(), kind));
        }
    } else {
        for (name, target) in &resolved.targets {
            let label = format!("//{}:{}", target.bazel_package, target.name(name));
            keys.insert(
                label,
                (name.to_owned(), target.kind.ok_or("unvalidated target")?),
            );
        }
    }
    if keys.is_empty() {
        if !project.native {
            runner.execute("configure", None, Vec::new())?;
        }
        return Ok(Report {
            runtime: Vec::new(),
            compile: Vec::new(),
            generated_headers: BTreeMap::new(),
        });
    }
    let selection = format!(
        "set({})",
        keys.keys()
            .map(String::as_str)
            .collect::<Vec<_>>()
            .join(" ")
    );
    let outputs = runner.outputs(&selection)?;
    let mut compile = if project.native || database {
        runner.compile_actions(Some(&selection), Vec::new())?
    } else {
        Vec::new()
    };
    for action in &mut compile {
        action.file = runner.path_in_workspace(&action.file);
    }
    let mut runtime = BTreeSet::new();
    let mut generated_headers = GeneratedHeaders::new();
    for metadata in outputs {
        let Some((name, kind)) = keys.get(&metadata.label) else {
            continue;
        };
        let row = if let Some(position) = rows.iter().position(|row| row.name == *name) {
            &mut rows[position]
        } else {
            let guid = project
                .project_guids
                .get(name)
                .cloned()
                .unwrap_or_else(|| identifier(&[&project.name, name]));
            rows.push(Projection {
                name: name.to_owned(),
                kind: *kind,
                dependencies: BTreeSet::new(),
                path: project_directory.join(format!("bazel-{guid}.vcxproj")),
                guid,
                files: BTreeMap::new(),
                filters: BTreeSet::new(),
                settings: BTreeMap::new(),
                artifacts: BTreeMap::new(),
                refresh_request: None,
                group: None,
                build_override: None,
                external: None,
            });
            rows.last_mut().expect("project was inserted")
        };
        if let Some(target) = resolved.targets.get(name) {
            let (files, filters) = collect_files(root, target)?;
            row.files.extend(files);
            row.filters.extend(filters);
            row.dependencies.extend(target.fields.edges().cloned());
        }
        if let Some(rule) = rules.get(&metadata.label) {
            row.dependencies.extend(
                rule.inputs
                    .iter()
                    .filter(|label| keys.contains_key(*label))
                    .cloned(),
            );
            for label in rule.sources.iter().chain(&rule.data) {
                let Some((package, file)) = label
                    .strip_prefix("//")
                    .and_then(|name| name.split_once(':'))
                else {
                    continue;
                };
                let path = Path::new(package).join(file);
                if root.join(&path).is_file() {
                    add_filters(&mut row.filters, path.parent().unwrap_or(Path::new("")));
                    row.files
                        .entry(path.clone())
                        .or_insert_with(|| resource_kind(&path));
                }
            }
        }
        let mut headers = Vec::new();
        for header in metadata.headers {
            if header.is_source {
                headers.push((runner.path_in_workspace(&header.path), ItemKind::Header));
            } else {
                generated_headers
                    .entry(name.clone())
                    .or_default()
                    .entry(header.short_path)
                    .or_default()
                    .insert(header.path);
            }
        }
        let sources = compile
            .iter()
            .filter(|action| action.target == metadata.label)
            .map(|action| (action.file.clone(), ItemKind::Source));
        for (path, kind) in headers.into_iter().chain(sources) {
            let display = path.strip_prefix(root).unwrap_or(&path);
            if display.is_relative() {
                add_filters(&mut row.filters, display.parent().unwrap_or(Path::new("")));
            }
            row.files.insert(display.to_owned(), kind);
        }
        row.settings.insert(
            profile,
            IntelliSense {
                includes: metadata
                    .includes
                    .iter()
                    .map(|path| Ok(path_text(path)?.to_owned()))
                    .collect::<Result<_>>()?,
                defines: metadata.defines.into_iter().collect(),
            },
        );
        runtime.extend(
            metadata
                .runfiles
                .iter()
                .filter(|file| {
                    file.extension()
                        .is_some_and(|ext| ext.eq_ignore_ascii_case("dll"))
                })
                .filter_map(|file| file.parent())
                .map(Path::to_owned),
        );
        let artifact = metadata
            .executable
            .as_ref()
            .or_else(|| metadata.files.first());
        if let Some(output) = artifact {
            let mut environment = BTreeMap::new();
            if metadata.executable.is_some() {
                environment.insert(
                    "RUNFILES_DIR".into(),
                    format!("{}.runfiles", output.display()),
                );
                environment.insert(
                    "RUNFILES_MANIFEST_FILE".into(),
                    format!("{}.runfiles_manifest", output.display()),
                );
            }
            row.artifacts.insert(
                profile,
                Artifact {
                    output: output.to_owned(),
                    rundir: root.to_owned(),
                    environment,
                },
            );
        }
    }
    Ok(Report {
        runtime: runtime.into_iter().collect(),
        compile,
        generated_headers,
    })
}
