use super::{add_requirement, runtime};
use crate::model::{Binding, Dependencies, Requirement, Visibility};
use serde::Deserialize;
use std::collections::BTreeMap;

#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
struct Document {
    host: Vec<Row>,
    build: Vec<Row>,
    options: BTreeMap<String, String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Row {
    reference: String,
    #[serde(default)]
    bindings: Vec<Component>,
    #[serde(default)]
    options: BTreeMap<String, String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Component {
    target: String,
    component: String,
    visibility: Option<Visibility>,
}

pub fn parse(contents: &str) -> mlua::Result<Dependencies> {
    let rows: Document = toml::from_str(contents).map_err(|error| runtime(error.to_string()))?;
    for (name, value) in &rows.options {
        validate_option(name, value)?;
    }
    Ok(Dependencies {
        host: requirements(rows.host, true)?,
        build: requirements(rows.build, false)?,
        options: rows.options,
    })
}

pub fn validate_option(name: &str, value: &str) -> mlua::Result<()> {
    let valid = name.rsplit_once(':').is_some_and(|(package, name)| {
        !package.is_empty()
            && package
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || b"-_.+/*?@".contains(&byte))
            && !name.is_empty()
            && name
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
    });
    if !valid || value.is_empty() || value.contains(['\n', '\r', '\0']) {
        return Err(runtime(format!(
            "expected a Conan option such as library/*:shared=True, received {name:?}"
        )));
    }
    Ok(())
}
fn requirements(rows: Vec<Row>, host: bool) -> mlua::Result<Vec<Requirement>> {
    let mut list = Vec::new();
    for row in rows {
        add_requirement(&mut list, row.reference)?;
        if !host && !row.bindings.is_empty() {
            return Err(runtime(
                "build requirements cannot declare target component bindings",
            ));
        }
        let requirement = list.last_mut().expect("added requirement");
        for component in row.bindings {
            if component.target.is_empty() || component.component.is_empty() {
                return Err(runtime(
                    "component bindings need a target and component name",
                ));
            }
            requirement.bindings.push(Binding {
                target: component.target,
                component: component.component,
                visibility: component.visibility.unwrap_or(Visibility::Private),
            });
        }
        for (name, value) in row.options {
            if name.is_empty()
                || !name
                    .bytes()
                    .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
                || value.contains(['\n', '\r', '\0'])
            {
                return Err(runtime(format!("invalid Conan option {name:?}")));
            }
            requirement.options.insert(name, value);
        }
    }
    Ok(list)
}
