use crate::lua_text::{push_string, push_value};
use crate::model::ProjectSpec;
use serde::Serialize;
use serde_json::{Value, json};

pub fn project(project: &ProjectSpec) -> Result<String, serde_json::Error> {
    let mut lua = String::new();
    statement(&mut lua, 0, "workspace", &project.name)?;
    if project.native {
        lua.push_str("    native()\n");
        if let Some(kind) = &project.native_kind {
            statement(&mut lua, 4, "nativekind", kind)?;
        }
    }
    statement(&mut lua, 4, "backend", project.backend)?;
    if project.backends.len() > 1 {
        statement(&mut lua, 4, "backends", &project.backends)?;
    }
    statement(&mut lua, 4, "cppstd", project.cppstd)?;
    statement(&mut lua, 4, "defaultprofile", &project.default_profile)?;
    if let Some(package) = &project.package {
        statement(&mut lua, 4, "package", package)?;
    }
    if !project.bazel_modules.is_empty() {
        statement(&mut lua, 4, "bazelmodules", &project.bazel_modules)?;
    }
    if !project.options.is_empty() {
        statement(&mut lua, 4, "options", &project.options)?;
    }
    if let Some(directory) = &project.solution_directory {
        statement(&mut lua, 4, "solutiondir", directory)?;
    }
    if !project.project_guids.is_empty() {
        statement(&mut lua, 4, "projectguids", &project.project_guids)?;
    }
    if project.settings.project.arguments().next().is_some() {
        statement(&mut lua, 4, "tools", &project.settings.project)?;
    }
    if !project.settings.quality.is_empty() {
        statement(&mut lua, 4, "qualitysettings", &project.settings.quality)?;
    }
    for (command, mut settings) in [
        (
            "xmakesettings",
            serde_json::to_value(&project.settings.xmake)?,
        ),
        (
            "bazelsettings",
            serde_json::to_value(&project.settings.bazel)?,
        ),
        (
            "conansettings",
            serde_json::to_value(&project.settings.conan)?,
        ),
    ] {
        omit_empty(&mut settings);
        if settings
            .as_object()
            .is_some_and(|fields| !fields.is_empty())
        {
            statement(&mut lua, 4, command, settings)?;
        }
    }
    if !project.dependencies.options.is_empty() {
        statement(&mut lua, 4, "conanoptions", &project.dependencies.options)?;
    }
    for (name, profile) in &project.profiles {
        lua.push('\n');
        statement(&mut lua, 0, "profile", name)?;
        statement(&mut lua, 4, "compiler", profile.compiler)?;
        statement(&mut lua, 4, "mode", profile.mode)?;
        if profile.cppstd != project.cppstd {
            statement(&mut lua, 4, "cppstd", profile.cppstd)?;
        }
        if let Some(runtime) = profile.runtime {
            statement(&mut lua, 4, "runtime", runtime)?;
        }
        let settings = serde_json::to_value(&profile.options)?;
        if settings != json!({ "platform": "windows" }) {
            statement(&mut lua, 4, "profilesettings", settings)?;
        }
    }
    for (name, target) in &project.targets {
        lua.push('\n');
        statement(&mut lua, 0, "project", name)?;
        let mut settings = serde_json::to_value(target)?;
        omit_empty(&mut settings);
        statement(&mut lua, 4, "targetsettings", &settings)?;
    }
    for (name, extension) in &project.extensions {
        lua.push_str("\nextension(");
        push_string(&mut lua, name);
        lua.push_str(", ");
        let mut settings = serde_json::to_value(extension)?;
        omit_empty(&mut settings);
        push_value(&mut lua, &settings, 0);
        lua.push_str(")\n");
    }
    for (name, launch) in &project.launches {
        lua.push('\n');
        statement(&mut lua, 0, "launch", name)?;
        statement(&mut lua, 4, "launch_target", &launch.target)?;
        if let Some(directory) = &launch.directory {
            statement(&mut lua, 4, "working_directory", directory)?;
        }
        if !launch.arguments.is_empty() {
            statement(&mut lua, 4, "arguments", &launch.arguments)?;
        }
        if !launch.environment.is_empty() {
            statement(&mut lua, 4, "environment", &launch.environment)?;
        }
    }
    for (context, requirements) in [
        ("host", &project.dependencies.host),
        ("build", &project.dependencies.build),
    ] {
        for requirement in requirements {
            lua.push('\n');
            let mut metadata = json!({ "when": requirement.when, "options": requirement.options });
            omit_empty(&mut metadata);
            if metadata == json!({}) {
                let scope = if context == "host" {
                    "hostrequire"
                } else {
                    "buildrequire"
                };
                statement(&mut lua, 0, scope, &requirement.reference)?;
            } else {
                lua.push_str("requirementsettings(");
                push_string(&mut lua, context);
                lua.push_str(", ");
                push_string(&mut lua, &requirement.reference);
                lua.push_str(", ");
                push_value(&mut lua, &metadata, 0);
                lua.push_str(")\n");
            }
            for binding in &requirement.bindings {
                lua.push_str("    component(");
                push_string(&mut lua, &binding.target);
                lua.push_str(", ");
                push_string(&mut lua, &binding.component);
                lua.push_str(", ");
                push_value(&mut lua, &serde_json::to_value(binding.visibility)?, 4);
                lua.push_str(")\n");
            }
        }
    }
    Ok(crate::manifest::style::premake_region(lua))
}

fn statement(
    lua: &mut String,
    indent: usize,
    command: &str,
    data: impl Serialize,
) -> Result<(), serde_json::Error> {
    let value = serde_json::to_value(data)?;
    lua.extend(std::iter::repeat_n(' ', indent));
    lua.push_str(command);
    if value.is_number() || value.is_boolean() {
        lua.push('(');
        push_value(lua, &value, indent);
        lua.push(')');
    } else {
        lua.push(' ');
        push_value(lua, &value, indent);
    }
    lua.push('\n');
    Ok(())
}

fn omit_empty(value: &mut Value) {
    match value {
        Value::Object(object) => {
            object.values_mut().for_each(omit_empty);
            object.retain(|_, value| match value {
                Value::Null => false,
                Value::Array(values) => !values.is_empty(),
                Value::Object(values) => !values.is_empty(),
                _ => true,
            });
        }
        Value::Array(values) => values.iter_mut().for_each(omit_empty),
        _ => {}
    }
}
