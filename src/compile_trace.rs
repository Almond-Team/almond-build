use crate::build;
use crate::model::{Compiler, ProjectSpec};
use crate::process::{Cancellation, CommandSpec};
use crate::storage::workspace_directory;
use serde_json::{Value, json};
use std::ffi::OsString;
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::Duration;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

pub fn execute(
    root: &Path,
    project: &mut ProjectSpec,
    mut options: build::Options,
) -> Result<Value> {
    let (_, profile) = project.profile(options.profile.as_deref())?;
    options.trace = true;
    if matches!(profile.compiler, Compiler::ClangCl) {
        let report = build::execute(root, project, build::Command::Rebuild(options))?;
        let directory = report
            .trace_directory
            .as_deref()
            .ok_or("missing compiler output path")?;
        return Ok(json!({"traces": clang_traces(directory)?, "build": report}));
    }
    let cancellation = Cancellation::from_console()?;
    let vcperf = crate::toolchain::visual_studio(root, &project.settings, &cancellation)?
        .driver
        .with_file_name("vcperf.exe");
    if !vcperf.is_file() {
        return Err(format!("MSVC Build Insights requires {}", vcperf.display()).into());
    }
    let output_root = workspace_directory(root, Path::new("build/compile-trace"))?;
    let output = tempfile::Builder::new()
        .prefix("almond-")
        .tempdir_in(output_root)?
        .keep();
    let session = output
        .file_name()
        .ok_or("missing trace session name")?
        .to_os_string();
    let raw = output.join("compile.raw.etl");
    let trace = output.join("compile.json");
    invoke(
        root,
        &vcperf,
        vec![
            "/start".into(),
            "/noadmin".into(),
            "/level3".into(),
            session.clone(),
        ],
        "vcperf-start-",
        &cancellation,
    )?;
    let compiled = build::execute(root, project, build::Command::Rebuild(options));
    let stopped = invoke(
        root,
        &vcperf,
        vec!["/stopnoanalyze".into(), session, raw.as_os_str().into()],
        "vcperf-stop-",
        &Cancellation::default(),
    );
    let report = match (compiled, stopped) {
        (Ok(report), Ok(())) => report,
        (Err(build_error), Ok(())) => return Err(build_error),
        (Ok(_), Err(stop_error)) => return Err(stop_error),
        (Err(build_error), Err(stop_error)) => {
            return Err(format!(
                "build failed: {build_error}; stopping the trace also failed: {stop_error}"
            )
            .into());
        }
    };
    invoke(
        root,
        &vcperf,
        vec![
            "/analyze".into(),
            "/templates".into(),
            raw.as_os_str().into(),
            "/timetrace".into(),
            trace.as_os_str().into(),
        ],
        "vcperf-analyze-",
        &cancellation,
    )?;
    Ok(json!({"trace": trace, "etl": raw, "build": report}))
}

fn clang_traces(directory: &Path) -> Result<Vec<PathBuf>> {
    let directory = dunce::canonicalize(directory)?;
    let mut traces = Vec::new();
    for entry in walkdir::WalkDir::new(&directory).sort_by_file_name() {
        let entry = entry?;
        let path = entry.path();
        if !entry.file_type().is_file()
            || path
                .extension()
                .is_none_or(|value| !value.eq_ignore_ascii_case("json"))
        {
            continue;
        }
        let mut header = Vec::new();
        fs::File::open(path)?.take(1024).read_to_end(&mut header)?;
        if header
            .windows(b"\"traceEvents\"".len())
            .any(|window| window == b"\"traceEvents\"")
        {
            traces.push(entry.into_path());
        }
    }
    if traces.is_empty() {
        return Err(format!(
            "Clang emitted no time-trace JSON in {}",
            directory.display()
        )
        .into());
    }
    Ok(traces)
}

fn invoke(
    root: &Path,
    executable: &Path,
    args: Vec<OsString>,
    label: &str,
    cancellation: &Cancellation,
) -> Result<()> {
    let spec = CommandSpec {
        executable: executable.into(),
        directory: root.into(),
        args,
        environment: Default::default(),
        timeout: Duration::from_secs(900),
    };
    spec.run(&root.join("build/almond/logs"), label, cancellation)?
        .require_success(executable)?;
    Ok(())
}
