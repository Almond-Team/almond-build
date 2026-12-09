use crate::build;
use crate::model::{ProjectSpec, TargetKind};
use crate::process::{Cancellation, CommandSpec};
use crate::storage::write_if_changed;
use clap::Subcommand;
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::ffi::OsString;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::Duration;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const CONFIGURATION: &[&str] = &[
    "key",
    "compiler",
    "compiler_version",
    "msvc_toolset",
    "sdk_version",
    "cppstd",
    "mode",
    "crt",
];
const MEASUREMENT: &[&str] = &[
    "kind",
    "testbed",
    "cpu",
    "machine",
    "os",
    "builder",
    "isa",
    "backend",
    "benchmark_version",
    "warmup_seconds",
    "min_seconds",
    "repetitions",
];
const NOISE: f64 = 1.0;

#[derive(Subcommand)]
pub enum Command {
    /// List benchmark targets declared by the project.
    List(build::CheckOptions),
    /// Build and run matching benchmark targets.
    Run(build::CheckOptions),
    /// Save a validated measurement series as an immutable named baseline.
    Baseline {
        name: String,
        #[arg(long)]
        series: PathBuf,
        #[arg(long, default_value = "build/benchmarks/history")]
        history: PathBuf,
    },
    /// Write an offline HTML and JSON benchmark report.
    Report {
        #[arg(long)]
        series: PathBuf,
        #[arg(long)]
        baseline: Option<PathBuf>,
        #[arg(long)]
        output: PathBuf,
    },
    /// Report the renderer available for local bench reports.
    PrepareReport,
    /// Verify or download the pinned Bencher executable.
    Prepare {
        #[arg(long)]
        offline: bool,
    },
    /// Write a synthetic Bencher request without contacting a server.
    Probe {
        #[arg(long)]
        host: String,
        #[arg(long)]
        output: PathBuf,
        #[arg(long, hide = true)]
        request_only: bool,
    },
    /// Submit an explicit Google Benchmark result to a configured Bencher server.
    Publish {
        #[arg(long)]
        host: String,
        #[arg(long)]
        project: String,
        #[arg(long)]
        branch: String,
        #[arg(long)]
        testbed: String,
        #[arg(long)]
        raw: PathBuf,
    },
}

impl Command {
    pub fn operation(&self) -> &'static str {
        match self {
            Self::List(_) => "perf.bench.list",
            Self::Run(_) => "perf.bench.run",
            Self::Baseline { .. } => "perf.bench.baseline",
            Self::Report { .. } => "perf.bench.report",
            Self::PrepareReport => "perf.bench.prepare-report",
            Self::Prepare { .. } => "perf.bench.prepare",
            Self::Probe { .. } => "perf.bench.probe",
            Self::Publish { .. } => "perf.bench.publish",
        }
    }
}

#[derive(Deserialize)]
struct Series {
    schema: u32,
    date: String,
    binary_sha256: String,
    configuration: BTreeMap<String, Value>,
    measurement: BTreeMap<String, Value>,
    cases: BTreeMap<String, Vec<Repetition>>,
}

#[derive(Deserialize)]
struct Repetition {
    operation: String,
    size: u64,
    threads: u32,
    index: usize,
    iterations: u64,
    wall_ns: f64,
    cpu_ns: f64,
}

pub fn execute(root: &Path, project: &mut ProjectSpec, command: Command) -> Result<Value> {
    match command {
        Command::List(options) => build::checks(
            root,
            project,
            build::Checks::List(options),
            TargetKind::Benchmark,
        ),
        Command::Run(options) => build::checks(
            root,
            project,
            build::Checks::Run(options),
            TargetKind::Benchmark,
        ),
        other => without_project(root, other),
    }
}

pub fn without_project(root: &Path, command: Command) -> Result<Value> {
    match command {
        Command::Baseline {
            name,
            series,
            history,
        } => {
            require_name(&name)?;
            let bytes = fs::read(root.join(series))?;
            let series = read_series(&bytes)?;
            if kind(&series) == "hosted-smoke" {
                return Err("a hosted smoke run cannot become a benchmark baseline".into());
            }
            let directory = root.join(history).join("baselines");
            fs::create_dir_all(&directory)?;
            let path = directory.join(format!("{name}.json"));
            let mut candidate = tempfile::NamedTempFile::new_in(directory)?;
            candidate.write_all(&bytes)?;
            candidate.persist_noclobber(&path)?;
            Ok(json!({"baseline":path,"date":series.date}))
        }
        Command::Report {
            series,
            baseline,
            output,
        } => {
            let current = read_series(&fs::read(root.join(series))?)?;
            let baseline = baseline
                .map(|path| read_series(&fs::read(root.join(path))?))
                .transpose()?;
            let summary = compare(&current, baseline.as_ref());
            let output = root.join(output);
            let json_path = output.with_extension("json");
            if output == json_path {
                return Err("choose an HTML output path for the report".into());
            }
            fs::create_dir_all(output.parent().ok_or("report path has no parent")?)?;
            write_if_changed(&json_path, &serde_json::to_vec_pretty(&summary)?)?;
            write_if_changed(&output, html(&summary).as_bytes())?;
            Ok(json!({"report":output,"summary":json_path}))
        }
        Command::PrepareReport => Ok(json!({"renderer":"built-in-html","offline":true})),
        Command::Prepare { offline } => Ok(
            json!({"bencher":crate::environment::bencher(root, offline, &Cancellation::from_console()?)?}),
        ),
        Command::Probe {
            host,
            output,
            request_only: _,
        } => {
            let output = root.join(output);
            fs::create_dir(&output)?;
            let raw = output.join("synthetic-google-benchmark.json");
            let rows = [64, 512]
                .into_iter()
                .enumerate()
                .map(|(index, size)| {
                    let wall = 100.0 + index as f64 * 50.0;
                    let name = format!("Example/size:{size}");
                    json!({"name":name,"run_name":name,"run_type":"iteration","iterations":1000,
                    "family_index":0,"per_family_instance_index":index,"threads":1,
                    "real_time":wall,"cpu_time":wall,"time_unit":"ns"})
                })
                .collect::<Vec<_>>();
            write_if_changed(
                &raw,
                &serde_json::to_vec_pretty(&json!({"context":{"date":"2000-01-01T00:00:00Z",
                "library_version":"v1.10.0","caches":[]},"benchmarks":rows}))?,
            )?;
            let mut args = vec![OsString::from("bencher")];
            args.extend(bencher_args(
                &raw,
                &host,
                "cpp-adapter-check",
                "synthetic",
                "synthetic-windows-x64",
            ));
            args.extend(["--dry-run".into(), "--hash".into(), "0".repeat(40).into()]);
            let path = output.join("request.json");
            let command = args
                .iter()
                .map(|arg| {
                    arg.to_str()
                        .ok_or("Bencher request needs Unicode arguments")
                })
                .collect::<std::result::Result<Vec<_>, _>>()?;
            write_if_changed(
                &path,
                &serde_json::to_vec_pretty(&json!({"command":command,"input":raw}))?,
            )?;
            Ok(json!({"request":path,"input":raw}))
        }
        Command::Publish {
            host,
            project,
            branch,
            testbed,
            raw,
        } => {
            let raw = dunce::canonicalize(root.join(raw))?;
            let benchmark: Value = serde_json::from_slice(&fs::read(&raw)?)?;
            if benchmark["benchmarks"].as_array().is_none_or(Vec::is_empty) {
                return Err("the Bencher submission has no Google Benchmark measurements".into());
            }
            let cancellation = Cancellation::from_console()?;
            let spec = CommandSpec {
                executable: crate::environment::bencher(root, true, &cancellation)?,
                directory: root.into(),
                args: bencher_args(&raw, &host, &project, &branch, &testbed),
                environment: Default::default(),
                timeout: Duration::from_secs(300),
            };
            let output = spec
                .run(
                    &root.join("build/almond/logs"),
                    "bencher-publish-",
                    &cancellation,
                )?
                .require_success(&spec.executable)?;
            Ok(json!({"input":raw,"output":output}))
        }
        Command::List(_) | Command::Run(_) => unreachable!("benchmark targets require a project"),
    }
}

fn require_name(name: &str) -> Result<()> {
    if name
        .as_bytes()
        .first()
        .is_none_or(|byte| !byte.is_ascii_alphanumeric())
        || !name
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || b"_.-".contains(&byte))
    {
        return Err("a baseline name requires letters, digits, dots, underscores or dashes".into());
    }
    Ok(())
}

fn bencher_args(
    path: &Path,
    host: &str,
    project: &str,
    branch: &str,
    testbed: &str,
) -> Vec<OsString> {
    vec![
        "run".into(),
        "--adapter".into(),
        "cpp_google".into(),
        "--file".into(),
        path.as_os_str().into(),
        "--host".into(),
        host.into(),
        "--project".into(),
        project.into(),
        "--branch".into(),
        branch.into(),
        "--testbed".into(),
        testbed.into(),
    ]
}

fn read_series(bytes: &[u8]) -> Result<Series> {
    let series: Series = serde_json::from_slice(bytes)?;
    if series.schema != 1
        || series.date.is_empty()
        || series.binary_sha256.len() != 64
        || !series
            .binary_sha256
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit())
        || series.cases.is_empty()
    {
        return Err("invalid measurement series schema, binary hash, date or cases".into());
    }
    for (fields, scope) in [
        (CONFIGURATION, &series.configuration),
        (MEASUREMENT, &series.measurement),
    ] {
        if let Some(field) = fields.iter().find(|field| {
            scope
                .get(**field)
                .is_none_or(|value| value.is_null() || value.as_str() == Some(""))
        }) {
            return Err(format!("missing benchmark metadata field {field}").into());
        }
    }
    let repetitions = series.measurement["repetitions"].as_u64().unwrap_or(0);
    if !matches!(kind(&series), "local" | "measurement" | "hosted-smoke")
        || repetitions
            < if kind(&series) == "hosted-smoke" {
                1
            } else {
                2
            }
        || ["min_seconds", "warmup_seconds"].into_iter().any(|key| {
            series.measurement[key]
                .as_f64()
                .is_none_or(|number| number <= 0.0)
        })
    {
        return Err("invalid benchmark measurement policy".into());
    }
    for (name, rows) in &series.cases {
        if rows.len() as u64 != repetitions
            || rows.iter().enumerate().any(|(index, row)| {
                row.index != index
                    || row.wall_ns <= 0.0
                    || row.cpu_ns < 0.0
                    || row.iterations == 0
                    || parameters(row) != parameters(&rows[0])
            })
        {
            return Err(format!("invalid benchmark repetitions for {name}").into());
        }
    }
    Ok(series)
}

fn kind(series: &Series) -> &str {
    series.measurement["kind"].as_str().unwrap_or("")
}

fn parameters(row: &Repetition) -> (&str, u64, u32) {
    (&row.operation, row.size, row.threads)
}

fn compare(current: &Series, baseline: Option<&Series>) -> Value {
    let mut differences = Vec::new();
    if let Some(baseline) = baseline {
        if kind(current) == "hosted-smoke" || kind(baseline) == "hosted-smoke" {
            differences.push("hosted smoke cannot establish a performance baseline".into());
        }
        for (fields, scope, left, right) in [
            (
                CONFIGURATION,
                "configuration",
                &current.configuration,
                &baseline.configuration,
            ),
            (
                MEASUREMENT,
                "measurement",
                &current.measurement,
                &baseline.measurement,
            ),
        ] {
            for name in fields.iter().filter(|name| left[**name] != right[**name]) {
                differences.push(format!("{scope}.{name} differs"));
            }
        }
        if current.cases.keys().ne(baseline.cases.keys()) {
            differences.push("operation or size set differs".into());
        }
        for (name, rows) in &current.cases {
            if baseline
                .cases
                .get(name)
                .is_some_and(|other| parameters(&rows[0]) != parameters(&other[0]))
            {
                differences.push(format!("{name} parameters differ"));
            }
        }
    }
    let mut random = 0x9e3779b97f4a7c15;
    let mut cases = BTreeMap::new();
    for (name, rows) in &current.cases {
        let (mut value, means) = statistics(rows, &mut random);
        value["operation"] = json!(rows[0].operation);
        value["size"] = json!(rows[0].size);
        value["repetitions"] = json!(rows.len());
        if let Some(baseline) = baseline.filter(|_| differences.is_empty()) {
            let (base, prior) = statistics(&baseline.cases[name], &mut random);
            let delta = 100.0
                * (value["mean_ns"].as_f64().expect("mean")
                    / base["mean_ns"].as_f64().expect("baseline mean")
                    - 1.0);
            let distribution = means
                .into_iter()
                .zip(prior)
                .map(|(a, b)| 100.0 * (a / b - 1.0))
                .collect();
            let [lower, upper] = interval(distribution);
            let verdict = if lower > NOISE {
                "regressed"
            } else if upper < -NOISE {
                "improved"
            } else if lower >= -NOISE && upper <= NOISE {
                "within noise"
            } else {
                "inconclusive"
            };
            value["baseline"] = base;
            value["change"] =
                json!({"percent":delta,"confidence95_percent":[lower,upper],"verdict":verdict});
        }
        cases.insert(name, value);
    }
    json!({"current_date":current.date,"baseline_date":baseline.map(|series| &series.date),
        "incompatibilities":differences,"noise_percent":NOISE,"cases":cases})
}

fn statistics(rows: &[Repetition], random: &mut u64) -> (Value, Vec<f64>) {
    let mut values: Vec<_> = rows.iter().map(|row| row.wall_ns).collect();
    values.sort_by(f64::total_cmp);
    let n = values.len() as f64;
    let mean = values.iter().sum::<f64>() / n;
    let variance = (n > 1.0).then(|| {
        values
            .iter()
            .map(|value| (value - mean).powi(2))
            .sum::<f64>()
            / (n - 1.0)
    });
    let mut means = Vec::new();
    if values.len() > 1 {
        for _ in 0..5000 {
            let sampled = (0..values.len())
                .map(|_| {
                    *random ^= *random >> 12;
                    *random ^= *random << 25;
                    *random ^= *random >> 27;
                    values[(random.wrapping_mul(0x2545f4914f6cdd1d) % values.len() as u64) as usize]
                })
                .sum::<f64>()
                / n;
            means.push(sampled);
        }
    }
    (
        json!({"mean_ns":mean,"std_ns":variance.map(f64::sqrt),"variance_ns2":variance,"median_ns":quantile(&values,0.5),
        "min_ns":values.first(),"max_ns":values.last(),"p95_ns":variance.map(|_| quantile(&values,0.95)),
        "confidence95_ns":variance.map(|_| interval(means.clone()))}),
        means,
    )
}

fn interval(mut values: Vec<f64>) -> [f64; 2] {
    values.sort_by(f64::total_cmp);
    [quantile(&values, 0.025), quantile(&values, 0.975)]
}

fn quantile(values: &[f64], fraction: f64) -> f64 {
    let x = fraction * (values.len() - 1) as f64;
    let left = x.floor() as usize;
    values[left] + x.fract() * (values[x.ceil() as usize] - values[left])
}

fn html(summary: &Value) -> String {
    let mut text = String::from(
        "<!doctype html><html lang=\"en\"><meta charset=\"utf-8\"><title>Benchmark results</title><style>body{font:16px system-ui;margin:3rem;color:#17233a} table{border-collapse:collapse} th,td{border:1px solid #cbd3df;padding:.6rem 1rem;text-align:right} th:first-child,td:first-child{text-align:left}</style><h1>Benchmark results</h1>",
    );
    if let Some(reasons) = summary["incompatibilities"]
        .as_array()
        .filter(|rows| !rows.is_empty())
    {
        text.push_str("<h2>Comparison unavailable</h2><ul>");
        for reason in reasons {
            text.push_str(&format!(
                "<li>{}</li>",
                escape(reason.as_str().unwrap_or(""))
            ));
        }
        text.push_str("</ul>");
    }
    text.push_str("<table><thead><tr><th>Case</th><th>Mean ns</th><th>Median ns</th><th>Change %</th><th>Verdict</th></tr></thead><tbody>");
    if let Some(cases) = summary["cases"].as_object() {
        for (name, row) in cases {
            let mean = row["mean_ns"].as_f64().unwrap_or(0.0);
            let median = row["median_ns"].as_f64().unwrap_or(0.0);
            let change = row["change"]["percent"]
                .as_f64()
                .map(|value| format!("{value:+.2}"))
                .unwrap_or_default();
            text.push_str(&format!("<tr><td>{}</td><td>{mean:.3}</td><td>{median:.3}</td><td>{change}</td><td>{}</td></tr>",
                escape(name), escape(row["change"]["verdict"].as_str().unwrap_or(""))));
        }
    }
    text.push_str("</tbody></table></html>\n");
    text
}

pub(crate) fn escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}
