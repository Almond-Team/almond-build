use crate::model::Target;
use globset::{GlobBuilder, GlobMatcher, GlobSetBuilder};
use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Clone, Copy)]
pub enum ItemKind {
    Source,
    Header,
    Resource,
    Natvis,
    Other,
}

pub fn resource_kind(path: &Path) -> ItemKind {
    let extension = path.extension().and_then(|value| value.to_str());
    match extension.map(str::to_ascii_lowercase).as_deref() {
        Some("rc") => ItemKind::Resource,
        Some("natvis") => ItemKind::Natvis,
        _ => ItemKind::Other,
    }
}

pub fn generated_kind(path: &Path) -> ItemKind {
    match path
        .extension()
        .and_then(|value| value.to_str())
        .map(str::to_ascii_lowercase)
        .as_deref()
    {
        Some("h" | "hh" | "hpp" | "hxx" | "inl") => ItemKind::Header,
        Some("c" | "cc" | "cpp" | "cxx" | "cppm" | "ixx" | "mpp" | "cxxm" | "ccm") => {
            ItemKind::Source
        }
        _ => resource_kind(path),
    }
}

type Files = (BTreeMap<PathBuf, ItemKind>, BTreeSet<PathBuf>);

pub fn collect_files(root: &Path, target: &Target) -> Result<Files> {
    let mut filters = BTreeSet::new();
    let mut files = BTreeMap::new();
    let mut scans = BTreeMap::<PathBuf, Vec<(GlobMatcher, ItemKind)>>::new();
    for (patterns, kind) in [
        (&target.fields.sources, ItemKind::Source),
        (&target.fields.headers, ItemKind::Header),
        (&target.fields.resources, ItemKind::Other),
        (&target.fields.winresources, ItemKind::Resource),
        (&target.fields.natvis, ItemKind::Natvis),
    ] {
        for pattern in patterns {
            let normalized = pattern.replace('\\', "/");
            let prefix: PathBuf = normalized
                .split('/')
                .take_while(|part| !part.contains(['*', '?', '[', '{']))
                .collect();
            if prefix == Path::new(&normalized) {
                let path = root.join(&prefix);
                if path.is_dir() {
                    add_filters(&mut filters, &prefix);
                } else {
                    add_filters(&mut filters, prefix.parent().unwrap_or(Path::new("")));
                    if path.is_file() {
                        files.entry(prefix).or_insert(kind);
                    }
                }
                continue;
            }
            add_filters(&mut filters, &prefix);
            let matcher = GlobBuilder::new(&normalized)
                .literal_separator(true)
                .case_insensitive(cfg!(windows))
                .build()?
                .compile_matcher();
            scans.entry(prefix).or_default().push((matcher, kind));
        }
    }
    for (prefix, matchers) in scans {
        let directory = root.join(&prefix);
        if !directory.try_exists()? {
            continue;
        }
        if !dunce::canonicalize(&directory)?.starts_with(root) {
            return Err(format!(
                "glob directory leaves the workspace: {}",
                directory.display()
            )
            .into());
        }
        for item in walkdir::WalkDir::new(directory)
            .follow_root_links(false)
            .into_iter()
            .filter_entry(|item| {
                !prefix.as_os_str().is_empty()
                    || item.depth() != 1
                    || !matches!(
                        item.file_name().to_str(),
                        Some(".git" | ".almond" | ".venv" | ".xmake" | "build" | "target")
                    )
            })
        {
            let item = item?;
            if !item.file_type().is_file() {
                continue;
            }
            let relative = item.path().strip_prefix(root)?;
            if let Some((_, kind)) = matchers.iter().find(|(rule, _)| rule.is_match(relative)) {
                let previous = files.entry(relative.to_owned()).or_insert(*kind);
                if matches!(kind, ItemKind::Source) {
                    *previous = *kind;
                }
                add_filters(&mut filters, relative.parent().unwrap_or(Path::new("")));
            }
        }
    }
    for pattern in &target.fields.exclude_sources {
        let matcher = GlobBuilder::new(&pattern.replace('\\', "/"))
            .literal_separator(true)
            .case_insensitive(cfg!(windows))
            .build()?
            .compile_matcher();
        files.retain(|path, kind| !matches!(kind, ItemKind::Source) || !matcher.is_match(path));
    }
    if let Some(pch) = &target.fields.pch {
        let path = PathBuf::from(&pch.header);
        add_filters(&mut filters, path.parent().unwrap_or(Path::new("")));
        files.entry(path).or_insert(ItemKind::Header);
    }
    for generated in &target.fields.generated {
        let path = PathBuf::from(generated);
        add_filters(&mut filters, path.parent().unwrap_or(Path::new("")));
        let kind = generated_kind(&path);
        files.entry(path).or_insert(kind);
    }
    Ok((files, filters))
}

pub fn add_filters(filters: &mut BTreeSet<PathBuf>, directory: &Path) {
    filters.extend(
        directory
            .ancestors()
            .filter(|path| !path.as_os_str().is_empty() && *path != Path::new("."))
            .map(Path::to_owned),
    );
}

pub fn extension_paths(
    root: &Path,
    extension: &crate::model::Extension,
) -> Result<(PathBuf, Vec<PathBuf>)> {
    let file = dunce::canonicalize(root.join(&extension.path))?;
    if !file.starts_with(root) || !file.is_file() {
        return Err(format!(
            "extension source must be a workspace file: {}",
            extension.path
        )
        .into());
    }
    let declared = Target {
        fields: crate::model::TargetFields {
            sources: extension.inputs.clone(),
            ..Default::default()
        },
        ..Default::default()
    };
    let (paths, _) = collect_files(root, &declared)?;
    let mut inputs = Vec::new();
    for path in paths.into_keys() {
        let canonical = dunce::canonicalize(root.join(&path))?;
        if !canonical.starts_with(root) || !canonical.is_file() {
            return Err(format!("extension input leaves the workspace: {}", path.display()).into());
        }
        inputs.push(canonical);
    }
    Ok((file, inputs))
}

/// Object inputs must be selected by the same workspace glob rules as the IDE projection.
pub fn split_precompiled_sources(
    root: &Path,
    target: &Target,
) -> Result<Option<(Vec<String>, Vec<String>)>> {
    let Some(pch) = target
        .fields
        .pch
        .as_ref()
        .filter(|pch| !pch.exclude.is_empty())
    else {
        return Ok(None);
    };
    let mut exclusions = GlobSetBuilder::new();
    for pattern in &pch.exclude {
        exclusions.add(
            GlobBuilder::new(&pattern.replace('\\', "/"))
                .literal_separator(true)
                .case_insensitive(cfg!(windows))
                .build()?,
        );
    }
    let exclusions = exclusions.build()?;
    let (files, _) = collect_files(root, target)?;
    let (mut included, mut excluded) = (Vec::new(), Vec::new());
    for (path, kind) in files {
        if matches!(kind, ItemKind::Source) {
            let path_str = path
                .to_str()
                .ok_or("source paths require UTF-8")?
                .replace('\\', "/");
            if exclusions.is_match(&path) {
                excluded.push(path_str);
            } else {
                included.push(path_str);
            }
        }
    }
    Ok((!excluded.is_empty()).then_some((included, excluded)))
}
