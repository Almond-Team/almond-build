use serde_json::Value;
use std::io::{self, Write};

fn text<'a>(data: &'a Value, key: &str) -> &'a str {
    data[key].as_str().unwrap_or("-")
}

pub(super) fn summary(
    out: &mut impl Write,
    operation: &str,
    data: &Value,
    backend: Option<crate::model::Backend>,
) -> io::Result<()> {
    match operation {
        "ide.generate" | "ide.open" | "ide.refresh" => {
            writeln!(out, "  Solution  {}", text(data, "solution"))?;
            if let Some(path) = data["msbuild"].as_str() {
                writeln!(out, "  MSBuild   {path}")?;
            }
            if let Some(mode) = data["msbuild_mode"].as_str() {
                writeln!(out, "  MSBuild mode  {mode}")?;
            }
            if let Some(path) = data["vc_targets_path"].as_str() {
                writeln!(out, "  VCTargetsPath fallback  {path}")?;
            }
            let profiles = data["profiles"].as_object().map_or(0, |map| map.len());
            let targets = data["selected_targets"].as_array().map_or(0, Vec::len);
            let backend = match backend {
                Some(crate::model::Backend::Xmake) => "Xmake",
                Some(crate::model::Backend::Bazel) => "Bazel",
                None => "-",
            };
            writeln!(
                out,
                "  {backend}  {profiles} profiles, {targets} targets, {} files changed",
                data["changed_outputs"]
            )?;
            let cache = match text(data, "cache") {
                "inputs-match" => "inputs match, reused metadata",
                "native-metadata" => "queried native backend metadata",
                _ => "prepared export metadata",
            };
            writeln!(out, "  Cache     {cache}")?;
            if let Some(path) = data["compilation_database"].as_str() {
                writeln!(out, "  Database  {path}")?;
            }
            writeln!(out, "  Request   {}", text(data, "request"))?;
            if operation == "ide.open" {
                writeln!(out, "  Sent open request to the editor.")?;
            } else if data["changed_outputs"].as_u64().unwrap_or(0) > 0 {
                writeln!(out, "  Reload the solution in the IDE if requested.")?;
            }
        }
        "ide.run" | "ide.debug" => {
            writeln!(out, "  Solution  {}", text(data, "solution"))?;
            let launch = &data["launch"];
            writeln!(out, "  Launch    {}", text(launch, "launch"))?;
            build(out, launch)?;
        }
        "ide.watch" => writeln!(
            out,
            "  Stopped watching {}\n  Updates {}  Rejected {}  Rescans {}",
            text(data, "solution"),
            data["updates"],
            data["rejected_inputs"],
            data["rescans"]
        )?,
        _ if data.get("conan").is_some() && data.get("output").is_some() => build(out, data)?,
        _ => {
            if let Some(object) = data.as_object() {
                for (field, value) in object.iter().filter(|(_, value)| !value.is_null()) {
                    if let Some(text) = value.as_str() {
                        writeln!(out, "  {field}: {text}")?;
                    } else {
                        writeln!(out, "  {field}: {value}")?;
                    }
                }
            }
        }
    }
    Ok(())
}

fn build(out: &mut impl Write, report: &Value) -> io::Result<()> {
    for field in [
        "backend",
        "profile",
        "target",
        "compilation_database",
        "installed_prefix",
        "trace_directory",
        "coverage_binary",
    ] {
        if let Some(value) = report[field].as_str() {
            writeln!(out, "  {field}  {value}")?;
        }
    }
    let output = &report["output"];
    if let Some(code) = output["exit_code"].as_i64() {
        writeln!(out, "  Exit code  {code}")?;
    }
    for stream in ["stdout", "stderr"] {
        if let Some(path) = output[stream].as_str() {
            writeln!(out, "  {stream}  {path}")?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn bounded_ide_reports() -> io::Result<()> {
        for count in [1, 128] {
            let mut profiles = json!({});
            for i in 0..count {
                profiles[i.to_string()] = json!({"cache_inputs":["hidden"]});
            }
            let mut report = json!({"solution":"a.sln","profiles":profiles,"request":"xyz","selected_targets":["a","b"],"changed_outputs":0,
                "cache":"inputs-match","launch":{"launch":"demo","profile":"debug","target":"app","output":{"exit_code":0,"stdout":"run.log"}},"updates":2,"rescans":0,"rejected_inputs":1});
            if count > 1 {
                report["compilation_database"] = json!("db.json");
                report["cache"] = json!("prepared");
                report["changed_outputs"] = json!(4);
            }
            for operation in [
                "ide.generate",
                "ide.refresh",
                "ide.open",
                "ide.run",
                "ide.debug",
                "ide.watch",
            ] {
                let mut out = Vec::new();
                summary(
                    &mut out,
                    operation,
                    &report,
                    Some(crate::model::Backend::Bazel),
                )?;
                let text = String::from_utf8(out).unwrap();
                assert!(text.contains("a.sln") && !text.contains(['{', '[']) && text.len() < 400);
                if text.contains("Request") {
                    assert!(text.contains(&format!("{count} profiles, 2 targets")));
                    assert_eq!(text.contains("db.json"), count > 1);
                    assert_eq!(text.contains("reused metadata"), count == 1);
                } else if operation != "ide.watch" {
                    assert!(text.contains("demo") && text.contains("run.log"));
                }
            }
        }
        Ok(())
    }
}
