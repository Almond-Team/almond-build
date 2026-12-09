use super::Projection;
use crate::model::TargetKind;
use globset::{GlobBuilder, GlobMatcher};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, thiserror::Error)]
pub(in crate::ide) enum Error {
    #[error("invalid target query: {0}")]
    Invalid(String),
    #[error("unknown solution target {0:?}")]
    Unknown(String),
    #[error("target query selected no projects")]
    Empty,
    #[error("solution target {0:?} has an unavailable dependency {1:?}")]
    MissingDependency(String, String),
}

pub(in crate::ide) enum Selection<'a> {
    All,
    Names(&'a [String]),
    Query(Vec<(Field, GlobMatcher)>),
}

pub(in crate::ide) enum Field {
    Name,
    Kind,
    Group,
}

impl<'a> Selection<'a> {
    pub fn parse(names: &'a [String], query: Option<&str>) -> Result<Self, Error> {
        let Some(query) = query else {
            return Ok(if names.is_empty() {
                Self::All
            } else {
                Self::Names(names)
            });
        };
        let mut criteria = Vec::new();
        for expression in query.split(',') {
            let (field, pattern) = expression
                .trim()
                .split_once('=')
                .filter(|(_, pattern)| !pattern.is_empty())
                .ok_or_else(|| {
                    Error::Invalid(format!("expected key=pattern, got {expression:?}"))
                })?;
            let field = match field {
                "name" => Field::Name,
                "kind" => Field::Kind,
                "group" => Field::Group,
                _ => return Err(Error::Invalid(format!("unknown criterion {field:?}"))),
            };
            let glob = GlobBuilder::new(pattern)
                .literal_separator(true)
                .build()
                .map_err(|error| Error::Invalid(error.to_string()))?;
            criteria.push((field, glob.compile_matcher()));
        }
        Ok(Self::Query(criteria))
    }

    pub fn apply(self, projects: &mut Vec<Projection<'_>>) -> Result<BTreeSet<String>, Error> {
        let index: BTreeMap<_, _> = projects
            .iter()
            .map(|row| (row.name.as_str(), row))
            .collect();
        let visible: BTreeSet<_> = match self {
            Self::All => return Ok(index.into_keys().map(String::from).collect()),
            Self::Names(names) => {
                for name in names {
                    if !index.contains_key(name.as_str()) {
                        return Err(Error::Unknown(name.to_owned()));
                    }
                }
                names.iter().map(String::as_str).collect()
            }
            Self::Query(criteria) => {
                let hits: BTreeSet<_> = projects
                    .iter()
                    .filter(|row| {
                        criteria.iter().all(|(field, glob)| {
                            let value = match field {
                                Field::Name => row.name.as_str(),
                                Field::Kind => kind(row.kind),
                                Field::Group => row.group.as_deref().unwrap_or(""),
                            };
                            glob.is_match(value)
                        })
                    })
                    .map(|row| row.name.as_str())
                    .collect();
                if hits.is_empty() {
                    return Err(Error::Empty);
                }
                hits
            }
        };
        let selected = visible.iter().map(|&name| name.to_owned()).collect();
        let mut included = visible;
        let mut queue: Vec<_> = included.iter().copied().collect();
        while let Some(name) = queue.pop() {
            for dependency in &index[name].dependencies {
                if !index.contains_key(dependency.as_str()) {
                    return Err(Error::MissingDependency(name.into(), dependency.clone()));
                }
                if included.insert(dependency.as_str()) {
                    queue.push(dependency);
                }
            }
        }
        let owned: BTreeSet<_> = included.into_iter().map(String::from).collect();
        projects.retain(|row| owned.contains(&row.name));
        Ok(selected)
    }
}

fn kind(kind: TargetKind) -> &'static str {
    match kind {
        TargetKind::HeaderOnly => "header-only",
        TargetKind::Static => "static",
        TargetKind::Shared => "shared",
        TargetKind::Library => "library",
        TargetKind::Executable => "executable",
        TargetKind::Test => "test",
        TargetKind::Benchmark => "benchmark",
    }
}
