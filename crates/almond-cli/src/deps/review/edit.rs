use super::{Add, Remove, Result};
use crate::lua_text;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use toml_edit::{Array, ArrayOfTables, DocumentMut, Item, Table, value};

pub enum Edit {
    Add(Add),
    Remove(Remove),
    Option(String, String),
}

impl Edit {
    pub fn apply(self, contents: &str) -> Result<String> {
        let mut document = contents.parse::<DocumentMut>()?;
        if let Self::Option(name, content) = self {
            let options = document
                .entry("options")
                .or_insert(Item::Table(Table::new()));
            let options = options
                .as_table_like_mut()
                .ok_or("options must be a table")?;
            options.insert(&name, value(content));
            return Ok(document.to_string());
        }
        let (key, package) = match &self {
            Self::Add(add) => (context(add.build), name(&add.reference)),
            Self::Remove(remove) => (context(remove.build), remove.package.as_str()),
            Self::Option(..) => unreachable!("option edit handled first"),
        };
        validate_package(package)?;
        match self {
            Self::Add(ref add) => {
                let row = declaration(add)?;
                let slot = document
                    .entry(key)
                    .or_insert(Item::ArrayOfTables(ArrayOfTables::new()));
                if let Some(rows) = slot.as_array_of_tables_mut() {
                    ensure_absent(
                        rows.iter()
                            .filter_map(|row| row.get("reference").and_then(Item::as_str)),
                        package,
                    )?;
                    rows.push(row);
                } else if let Some(rows) = slot.as_array_mut() {
                    ensure_absent(inline_references(rows), package)?;
                    rows.push(row.into_inline_table());
                } else {
                    return Err("expected a dependency array".into());
                }
            }
            Self::Remove(_) => {
                let slot = document
                    .get_mut(key)
                    .ok_or_else(|| format!("unknown {key} package {package:?}"))?;
                let unknown = || format!("unknown {key} package {package:?}");
                if let Some(rows) = slot.as_array_of_tables_mut() {
                    let index = rows
                        .iter()
                        .position(|row| {
                            row.get("reference")
                                .and_then(Item::as_str)
                                .is_some_and(|reference| name(reference) == package)
                        })
                        .ok_or_else(unknown)?;
                    rows.remove(index);
                } else if let Some(rows) = slot.as_array_mut() {
                    let index = inline_references(rows)
                        .position(|reference| name(reference) == package)
                        .ok_or_else(unknown)?;
                    rows.remove(index);
                } else {
                    return Err("expected a dependency array".into());
                }
            }
            Self::Option(..) => unreachable!("option edit handled first"),
        }
        Ok(document.to_string())
    }

    pub fn fragment(self, native: bool) -> Result<Value> {
        let file = if native { "conanfile.py" } else { "almond.lua" };
        let change = match self {
            Self::Add(add) => {
                let row = declaration(&add)?;
                let mut validation = DocumentMut::new();
                let mut rows = ArrayOfTables::new();
                rows.push(row);
                validation[context(add.build)] = Item::ArrayOfTables(rows);
                let dependencies =
                    crate::manifest::dependency_file::parse(&validation.to_string())?;
                let row = dependencies
                    .host
                    .first()
                    .or_else(|| dependencies.build.first())
                    .expect("validated one requirement");
                if native {
                    let method = if add.build {
                        "tool_requires"
                    } else {
                        "requires"
                    };
                    let reference = serde_json::to_string(&row.reference)?;
                    json!({"declaration": format!("self.{method}({reference})"), "bindings": row.bindings, "options": row.options})
                } else {
                    let mut fragment = String::new();
                    let reference = lua_text::quoted(&row.reference);
                    if row.options.is_empty() {
                        let method = if add.build {
                            "buildrequire"
                        } else {
                            "hostrequire"
                        };
                        fragment.push_str(&format!("{method} {reference}\n"));
                    } else {
                        fragment.push_str(&format!(
                            "requirementsettings(\"{}\", {reference}, {{ options = {{\n",
                            context(add.build)
                        ));
                        for (key, value) in &row.options {
                            fragment.push_str(&format!(
                                "    [{}] = {},\n",
                                lua_text::quoted(key),
                                lua_text::quoted(value)
                            ));
                        }
                        fragment.push_str("} })\n");
                    }
                    for binding in &row.bindings {
                        let visibility = serde_json::to_string(&binding.visibility)?;
                        fragment.push_str(&format!(
                            "    component({}, {}, {visibility})\n",
                            lua_text::quoted(&binding.target),
                            lua_text::quoted(&binding.component)
                        ));
                    }
                    json!({"declaration": fragment})
                }
            }
            Self::Remove(remove) => {
                validate_package(&remove.package)?;
                json!({"remove": remove.package, "context": context(remove.build)})
            }
            Self::Option(name, value) => {
                json!({"option":name, "value":value, "declaration":format!("[{}] = {}", lua_text::quoted(&name), lua_text::quoted(&value))})
            }
        };
        Ok(
            json!({"status": "manual-edit", "file": file, "change": change, "review": "almond deps lock preview"}),
        )
    }
}

pub fn replace_host(contents: &str, package: &str, reference: &str) -> Result<String> {
    let mut document = contents.parse::<DocumentMut>()?;
    let slot = document
        .get_mut("host")
        .ok_or("host dependencies are missing")?;
    let reference = if let Some(rows) = slot.as_array_of_tables_mut() {
        rows.iter_mut()
            .filter_map(|row| row.get_mut("reference").and_then(Item::as_value_mut))
            .find(|value| {
                value
                    .as_str()
                    .is_some_and(|current| name(current) == package)
            })
    } else if let Some(rows) = slot.as_array_mut() {
        rows.iter_mut()
            .filter_map(|row| {
                row.as_inline_table_mut()
                    .and_then(|row| row.get_mut("reference"))
            })
            .find(|value| {
                value
                    .as_str()
                    .is_some_and(|current| name(current) == package)
            })
    } else {
        None
    }
    .map(|slot| {
        let decor = slot.decor().clone();
        *slot = toml_edit::Value::from(reference);
        *slot.decor_mut() = decor;
    });
    reference.ok_or_else(|| format!("unknown host package {package:?}"))?;
    Ok(document.to_string())
}

fn declaration(add: &Add) -> Result<Table> {
    let mut row = Table::new();
    row["reference"] = value(&add.reference);
    if add.build && !add.bindings.is_empty() {
        return Err("build requirements cannot declare target component bindings".into());
    }
    if !add.bindings.is_empty() {
        let mut bindings = ArrayOfTables::new();
        for binding in &add.bindings {
            let (target, component) = binding
                .split_once('=')
                .ok_or("expected --bind TARGET=COMPONENT[:public|private]")?;
            let (component, visibility) = match component.rsplit_once(':') {
                Some((component, visibility @ ("public" | "private"))) => (component, visibility),
                _ => (component, "private"),
            };
            let mut item = Table::new();
            item["target"] = value(target);
            item["component"] = value(component);
            item["visibility"] = value(visibility);
            bindings.push(item);
        }
        row["bindings"] = Item::ArrayOfTables(bindings);
    }
    if !add.options.is_empty() {
        let mut options = BTreeMap::new();
        for option in &add.options {
            let (key, setting) = option
                .split_once('=')
                .ok_or("expected --option NAME=VALUE")?;
            if options.insert(key, setting).is_some() {
                return Err(format!("repeated Conan option {key:?}").into());
            }
        }
        let values = options
            .into_iter()
            .map(|(key, setting)| (key, value(setting)))
            .collect::<Table>();
        row["options"] = Item::Table(values);
    }
    Ok(row)
}

fn ensure_absent<'a>(mut references: impl Iterator<Item = &'a str>, package: &str) -> Result<()> {
    if references.any(|reference| name(reference) == package) {
        return Err(format!(
            "package {package:?} is already declared; edit the reference or preview deps update"
        )
        .into());
    }
    Ok(())
}

fn inline_references(rows: &Array) -> impl Iterator<Item = &str> {
    rows.iter().map(|row| {
        row.as_inline_table()
            .and_then(|row| row.get("reference"))
            .and_then(toml_edit::Value::as_str)
            .expect("validated sidecar")
    })
}

pub fn validate_package(package: &str) -> Result<()> {
    if package.is_empty()
        || !package
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.'))
    {
        return Err(format!("expected a Conan package name, got {package:?}").into());
    }
    Ok(())
}

fn name(reference: &str) -> &str {
    reference.split('/').next().unwrap_or(reference)
}

fn context(build: bool) -> &'static str {
    if build { "build" } else { "host" }
}
