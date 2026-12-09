use super::{Projection, Result};
use crate::model::{IdeProject, TargetKind};
use quick_xml::{Reader, XmlVersion, events::Event};
use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

pub struct Configurations {
    pub matched: BTreeMap<String, String>,
    pub fallback: String,
}

pub(super) fn project<'a>(
    root: &Path,
    name: &str,
    entry: &IdeProject,
    profiles: &[&str],
) -> Result<Projection<'a>> {
    let path = dunce::canonicalize(root.join(&entry.path))?;
    if !path.starts_with(root)
        || !path.is_file()
        || !path
            .extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("vcxproj"))
    {
        return Err(format!("{name:?} needs an existing .vcxproj inside the workspace").into());
    }
    let (guid, available) = read_project(&path)?;
    let fallback = available
        .first()
        .ok_or_else(|| format!("{name:?} declares no x64 configurations"))?
        .to_owned();
    let matched = profiles
        .iter()
        .filter_map(|&profile| {
            available
                .iter()
                .find(|candidate| candidate.eq_ignore_ascii_case(profile))
                .map(|candidate| (profile.to_owned(), candidate.to_owned()))
        })
        .collect();
    Ok(Projection {
        name: name.to_owned(),
        kind: TargetKind::HeaderOnly,
        dependencies: BTreeSet::new(),
        path,
        guid,
        files: BTreeMap::new(),
        filters: BTreeSet::new(),
        settings: BTreeMap::new(),
        artifacts: BTreeMap::new(),
        refresh_request: None,
        group: entry.options.group.clone(),
        build_override: Some(entry.options.build),
        external: Some(Configurations { matched, fallback }),
    })
}

fn read_project(path: &Path) -> Result<(String, BTreeSet<String>)> {
    let mut xml = Reader::from_file(path)?;
    xml.config_mut().trim_text(true);
    let mut buffer = Vec::new();
    let mut guid = None;
    let mut profiles = BTreeSet::new();
    let mut reading_guid = false;
    loop {
        match xml.read_event_into(&mut buffer)? {
            Event::Start(ref event) | Event::Empty(ref event)
                if event.local_name().as_ref() == "ProjectConfiguration" =>
            {
                if let Some(attribute) = event.try_get_attribute("Include")? {
                    let mapping = attribute.normalized_value(XmlVersion::Implicit1_0)?;
                    if let Some((profile, platform)) = mapping.split_once('|')
                        && platform.eq_ignore_ascii_case("x64")
                        && !profile.is_empty()
                        && !profile.contains(['"', '\r', '\n', '\t', '='])
                    {
                        profiles.insert(profile.to_owned());
                    }
                }
            }
            Event::Start(ref event) if event.local_name().as_ref() == "ProjectGuid" => {
                reading_guid = true;
            }
            Event::Text(content) if reading_guid => {
                let raw = content.as_ref();
                let value = raw
                    .strip_prefix('{')
                    .and_then(|value| value.strip_suffix('}'))
                    .unwrap_or(raw);
                let valid = value.len() == 36
                    && value.bytes().enumerate().all(|(index, byte)| {
                        if [8, 13, 18, 23].contains(&index) {
                            byte == b'-'
                        } else {
                            byte.is_ascii_hexdigit()
                        }
                    });
                if !valid || guid.replace(value.to_ascii_uppercase()).is_some() {
                    return Err(
                        format!("invalid or duplicate ProjectGuid in {}", path.display()).into(),
                    );
                }
            }
            Event::End(ref event) if event.local_name().as_ref() == "ProjectGuid" => {
                reading_guid = false;
            }
            Event::Eof => break,
            _ => {}
        }
        buffer.clear();
    }
    Ok((
        guid.ok_or_else(|| format!("missing ProjectGuid in {}", path.display()))?,
        profiles,
    ))
}
