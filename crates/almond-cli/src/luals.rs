use crate::process::Cancellation;
use crate::storage;
use jsonc_parser::ParseOptions;
use jsonc_parser::cst::{CstInputValue, CstObject, CstObjectProp, CstRootNode};
use serde::Serialize;
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

const LIBRARY: &str = ".almond/luals";
const DECLARATIONS: &[u8] = include_bytes!("../../../resources/luals/almond-build.lua");
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Serialize)]
pub struct Report {
    config: PathBuf,
    definitions: PathBuf,
    changed_outputs: usize,
}

pub fn install(root: &Path) -> Result<Report> {
    let cancellation = Cancellation::from_console()?;
    let _lock = crate::build::workspace_lock(root, &cancellation)?;
    let state = storage::workspace_directory(root, Path::new(".almond"))?;
    let inventory = state.join("luals-inventory.json");
    storage::recover(root, &inventory)?;

    // LuaLS tries the JSON file first when both names are present.
    let json = root.join(".luarc.json");
    let jsonc = root.join(".luarc.jsonc");
    let config = if storage::current_hash(&json)?.is_some() || !jsonc.try_exists()? {
        json
    } else {
        jsonc
    };
    let before = storage::current_hash(&config)?;
    let original = before.as_ref().map(|_| fs::read(&config)).transpose()?;
    let content = original.as_deref().unwrap_or(b"{}\n");
    let updated =
        update(root, content).map_err(|error| format!("{}: {error}", config.display()))?;
    let definitions = root.join(LIBRARY).join("almond-build.lua");
    let changed_outputs = storage::publish_with_baseline(
        root,
        &inventory,
        BTreeMap::from([
            (definitions.clone(), DECLARATIONS.to_vec()),
            (config.clone(), updated.into_bytes()),
        ]),
        &BTreeMap::from([(config.strip_prefix(root)?.to_owned(), before)]),
    )?;
    Ok(Report {
        config,
        definitions,
        changed_outputs,
    })
}

fn update(root: &Path, contents: &[u8]) -> Result<String> {
    let text = std::str::from_utf8(contents)?;
    let (bom, source) = match text.strip_prefix('\u{feff}') {
        Some(source) => ("\u{feff}", source),
        None => ("", text),
    };
    let document = CstRootNode::parse(
        source,
        &ParseOptions {
            allow_loose_object_property_names: false,
            ..ParseOptions::default()
        },
    )?;
    let config = document.object_value().ok_or("expected a JSON object")?;
    if setting(&config, "runtime.version")?.is_none() {
        config.append("runtime.version", "Lua 5.4".into());
    }
    if let Some(property) = setting(&config, "workspace.library")? {
        let paths = property
            .array_value()
            .ok_or("workspace.library must be an array")?;
        let installed = paths.elements().into_iter().any(|entry| {
            entry
                .as_string_lit()
                .and_then(|entry| entry.decoded_value().ok())
                .is_some_and(|path| root.join(path) == root.join(LIBRARY))
        });
        if !installed {
            paths.append(LIBRARY.into());
        }
    } else {
        config.append(
            "workspace.library",
            CstInputValue::Array(vec![LIBRARY.into()]),
        );
    }
    Ok(format!("{bom}{document}"))
}

fn setting(config: &CstObject, name: &str) -> Result<Option<CstObjectProp>> {
    let mut found = Vec::new();
    find_setting(config, name, &mut found);
    find_setting(config, &format!("Lua.{name}"), &mut found);
    if found.len() > 1 {
        return Err(format!("multiple values for {name}").into());
    }
    Ok(found.pop())
}

fn find_setting(config: &CstObject, name: &str, found: &mut Vec<CstObjectProp>) {
    for property in config.properties() {
        let Some(key) = property.name().and_then(|key| key.decoded_value().ok()) else {
            continue;
        };
        if key == name {
            found.push(property);
        } else if let Some(suffix) = name
            .strip_prefix(&key)
            .and_then(|tail| tail.strip_prefix('.'))
            && let Some(nested) = property.object_value()
        {
            find_setting(&nested, suffix, found);
        }
    }
}
