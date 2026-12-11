use super::{Record, Report, Result};
use crate::process::{self, Cancellation, CommandSpec};
use crate::{release, storage};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsStr;
use std::fs::{self, File};
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::time::Duration;

struct Sample {
    time: u64,
    thread: u32,
    leaf: String,
    weight: u64,
    frames: Vec<String>,
}

struct Wait {
    thread: u32,
    start: u64,
    ready: Option<u64>,
    reason: String,
    state: String,
}

type CompletedWaits = Vec<(Wait, u64)>;

pub(super) fn execute(root: &Path, options: Report, cancel: &Cancellation) -> Result<Value> {
    let record: Record = serde_json::from_slice(&fs::read(root.join(options.record))?)?;
    for (path, expected) in [
        (&record.trace, &record.trace_sha256),
        (&record.executable, &record.binary_sha256),
        (&record.pdb.path, &record.pdb_sha256),
    ] {
        if release::sha256(path)? != *expected {
            return Err(format!("profile artifact identity changed: {}", path.display()).into());
        }
    }
    let exe = if let Some(path) = options.xperf {
        process::find_executable(path.as_os_str(), root)?
    } else {
        process::find_executable(OsStr::new("xperf.exe"), root).or_else(|error| {
            let installed = std::env::var_os("ProgramFiles(x86)")
                .map(PathBuf::from)
                .map(|path| path.join("Windows Kits/10/Windows Performance Toolkit/xperf.exe"))
                .filter(|path| path.is_file());
            installed.ok_or(error)
        })?
    };
    let directory = root.join(options.output);
    fs::create_dir(&directory)?;
    let symbols = record.pdb.path.parent().ok_or("PDB path has no parent")?;
    let command = CommandSpec {
        executable: exe,
        args: vec![
            "-i".into(),
            record.trace.as_os_str().into(),
            "-symbols".into(),
            "-a".into(),
            "dumper".into(),
            "-stacktimeshifting".into(),
        ],
        directory: root.to_owned(),
        environment: BTreeMap::from([("_NT_SYMBOL_PATH".into(), Some(symbols.as_os_str().into()))]),
        timeout: Duration::from_secs(180),
    };
    let conversion = command
        .run(&directory, "xperf-", cancel)?
        .require_success(&command.executable)?;
    let (samples, waits) = parse(
        BufReader::new(File::open(&conversion.stdout)?),
        record.process_id,
    )?;
    let (hotspots, stacks) = summarize(&record, &samples, &waits);
    let folded = stacks
        .iter()
        .map(|(frames, count)| {
            let names = frames
                .iter()
                .map(|frame| frame.replace(';', ":"))
                .collect::<Vec<_>>()
                .join(";");
            format!("{names} {count}\n")
        })
        .collect::<String>();
    let html = options.html.then(|| directory.join("flamegraph.html"));
    let output = [
        ("hotspots.json", serde_json::to_vec_pretty(&hotspots)?),
        ("stacks.folded", folded.into_bytes()),
        (
            "cpu.speedscope.json",
            serde_json::to_vec(&speedscope(&samples))?,
        ),
        (
            "windows.perfetto.json",
            serde_json::to_vec(&perfetto(record.process_id, &samples, &waits))?,
        ),
    ];
    for (name, bytes) in output {
        storage::write_if_changed(&directory.join(name), &bytes)?;
    }
    if let Some(path) = &html {
        storage::write_if_changed(path, flamegraph(stacks).as_bytes())?;
    }
    Ok(
        json!({"hotspots": directory.join("hotspots.json"), "stacks": directory.join("stacks.folded"),
        "speedscope": directory.join("cpu.speedscope.json"), "perfetto": directory.join("windows.perfetto.json"),
        "html": html, "cpu_samples": hotspots["cpu_samples"]}),
    )
}

fn parse(input: impl BufRead, pid: u32) -> Result<(Vec<Sample>, CompletedWaits)> {
    let mut samples = Vec::new();
    let mut waits = Vec::new();
    let mut pending = BTreeMap::<u32, Wait>::new();
    let mut current: Option<Sample> = None;
    let matches_pid = |process: &str| {
        process.rsplit_once('(').is_some_and(|(_, tail)| {
            tail.strip_suffix(')')
                .and_then(|value| value.trim().parse::<u32>().ok())
                == Some(pid)
        })
    };
    for line in input.split(b'\n') {
        let bytes = line?;
        let line = String::from_utf8_lossy(&bytes);
        let name = line.split(',').next().unwrap_or("").trim();
        let columns = match name {
            "Stack" | "SampledProfile" | "ReadyThread" | "CSwitch" => csv_row(&line),
            _ => Vec::new(),
        };
        let row = |index: usize| columns.get(index).map(String::as_str).unwrap_or("");
        if name == "Stack"
            && let Some(sample) = &mut current
            && row(1).parse::<u64>().ok() == Some(sample.time)
            && row(2).parse::<u32>().ok() == Some(sample.thread)
        {
            sample.frames.push(row(5).into());
            continue;
        }
        finish_sample(current.take(), &mut samples);
        match name {
            "SampledProfile" if matches_pid(row(2)) => {
                current = Some(Sample {
                    time: row(1).parse()?,
                    thread: row(3).parse()?,
                    leaf: row(7).into(),
                    weight: row(8).parse()?,
                    frames: Vec::new(),
                });
            }
            "ReadyThread" if matches_pid(row(4)) => {
                if let Some(wait) = pending.get_mut(&row(5).parse()?)
                    && wait.ready.is_none()
                {
                    wait.ready = Some(row(1).parse()?);
                }
            }
            "CSwitch" => {
                if matches_pid(row(2))
                    && let Some(wait) = pending.remove(&row(3).parse()?)
                {
                    let end = row(1).parse()?;
                    if end >= wait.start {
                        waits.push((wait, end));
                    }
                }
                if matches_pid(row(8)) {
                    let thread = row(9).parse()?;
                    pending.insert(
                        thread,
                        Wait {
                            thread,
                            start: row(1).parse()?,
                            ready: None,
                            state: row(12).into(),
                            reason: row(13).into(),
                        },
                    );
                }
            }
            _ => {}
        }
    }
    finish_sample(current, &mut samples);
    if samples.is_empty() || samples.iter().any(|sample| sample.weight == 0) {
        return Err(format!("no valid sampled stacks for PID {pid}").into());
    }
    Ok((samples, waits))
}

fn finish_sample(sample: Option<Sample>, samples: &mut Vec<Sample>) {
    if let Some(mut sample) = sample {
        sample.frames.retain(|frame| !frame.is_empty());
        if sample.frames.is_empty() {
            sample.frames.push(std::mem::take(&mut sample.leaf));
        } else {
            sample.frames.reverse();
        }
        samples.push(sample);
    }
}

fn csv_row(line: &str) -> Vec<String> {
    let mut fields = Vec::new();
    let mut field = String::new();
    let mut quoted = false;
    let mut source = line.chars().peekable();
    while let Some(ch) = source.next() {
        match ch {
            '"' if quoted && source.peek() == Some(&'"') => {
                source.next();
                field.push('"');
            }
            '"' if quoted || field.trim().is_empty() => quoted = !quoted,
            ',' if !quoted => {
                fields.push(field.trim().to_owned());
                field.clear();
            }
            _ => field.push(ch),
        }
    }
    fields.push(field.trim().to_owned());
    fields
}

fn split_wait(row: &Wait, end: u64) -> (u64, u64, u64) {
    if let Some(ready) = row.ready.filter(|ready| (row.start..=end).contains(ready)) {
        (ready - row.start, end - ready, 0)
    } else if row.state == "Ready" {
        (0, end - row.start, 0)
    } else {
        (0, 0, end - row.start)
    }
}

fn summarize<'a>(
    record: &Record,
    samples: &'a [Sample],
    waits: &[(Wait, u64)],
) -> (Value, BTreeMap<&'a [String], u64>) {
    let mut functions = BTreeMap::<&str, (u64, u64)>::new();
    let mut stacks = BTreeMap::new();
    let mut hits = 0;
    for sample in samples {
        hits += sample.weight;
        *stacks.entry(sample.frames.as_slice()).or_default() += sample.weight;
        functions
            .entry(sample.frames.last().unwrap())
            .or_default()
            .0 += sample.weight;
        for frame in sample.frames.iter().collect::<BTreeSet<_>>() {
            functions.entry(frame).or_default().1 += sample.weight;
        }
    }
    let mut functions: Vec<_> = functions.into_iter().collect();
    functions.sort_by_key(|(name, (own, total))| {
        (std::cmp::Reverse(*own), std::cmp::Reverse(*total), *name)
    });
    let functions: Vec<_> = functions.into_iter().map(|(name, (own, total))| {
        json!({"function": name, "self_samples": own, "total_samples": total,
            "self_percent": 100.0 * own as f64 / hits as f64, "total_percent": 100.0 * total as f64 / hits as f64})
    }).collect();
    let mut blocked = BTreeMap::<&str, u64>::new();
    let mut ready = BTreeMap::<u32, u64>::new();
    let mut other = BTreeMap::<&str, u64>::new();
    for (wait, end) in waits {
        let (blocked_us, ready_us, other_us) = split_wait(wait, *end);
        if blocked_us > 0 {
            *blocked.entry(&wait.reason).or_default() += blocked_us;
        }
        if ready_us > 0 {
            *ready.entry(wait.thread).or_default() += ready_us;
        }
        if other_us > 0 {
            *other.entry(&wait.reason).or_default() += other_us;
        }
    }
    (
        json!({"record": record, "cpu_samples": hits, "functions": functions, "blocked_us": blocked,
        "ready_us_by_thread": ready, "off_cpu_without_ready_us": other}),
        stacks,
    )
}

fn speedscope(samples: &[Sample]) -> Value {
    let mut frames = BTreeMap::new();
    let mut names = Vec::new();
    let mut grouped = BTreeMap::<u32, Vec<(&Sample, Vec<usize>)>>::new();
    for sample in samples {
        let indexes = sample
            .frames
            .iter()
            .map(|frame| {
                *frames.entry(frame).or_insert_with(|| {
                    names.push(json!({"name": frame}));
                    names.len() - 1
                })
            })
            .collect();
        grouped
            .entry(sample.thread)
            .or_default()
            .push((sample, indexes));
    }
    let profiles = grouped.into_iter().map(|(thread, rows)| {
        let (indexes, weights): (Vec<_>, Vec<_>) = rows.into_iter()
            .map(|(sample, indexes)| (indexes, sample.weight)).unzip();
        json!({"type":"sampled", "name":format!("Thread {thread}"), "unit":"none", "startValue":0,
            "endValue": weights.iter().sum::<u64>(), "samples": indexes, "weights": weights})
    }).collect::<Vec<_>>();
    json!({"$schema": "https://www.speedscope.app/file-format-schema.json",
        "shared":{"frames":names}, "profiles":profiles, "activeProfileIndex":0, "name":"WPR CPU samples"})
}

fn perfetto(pid: u32, samples: &[Sample], waits: &[(Wait, u64)]) -> Value {
    let mut events = samples
        .iter()
        .map(|sample| {
            (
                sample.time,
                json!({
                    "name": sample.frames.last(), "ph":"i", "s":"t", "cat":"cpu-sample",
                    "pid":pid, "tid":sample.thread, "ts":sample.time,
                    "args":{"stack":sample.frames.join(" → "), "samples":sample.weight}
                }),
            )
        })
        .collect::<Vec<_>>();
    for (wait, end) in waits {
        let (blocked, ready, other) = split_wait(wait, *end);
        for (start, duration, name, category) in [
            (wait.start, blocked + other, wait.reason.as_str(), "off-cpu"),
            (end - ready, ready, "Ready to run", "ready"),
        ] {
            if duration > 0 {
                events.push((
                    start,
                    json!({"name":name, "ph":"X", "cat":category, "pid":pid,
                    "tid":wait.thread, "ts":start, "dur":duration}),
                ));
            }
        }
    }
    events.sort_by_key(|row| row.0);
    json!({"traceEvents":events.into_iter().map(|row| row.1).collect::<Vec<_>>()})
}

#[derive(Default)]
struct Flame<'a> {
    count: u64,
    children: BTreeMap<&'a str, Flame<'a>>,
}

fn flamegraph(stacks: BTreeMap<&[String], u64>) -> String {
    let mut root = Flame::default();
    for (stack, count) in stacks {
        root.count += count;
        let mut node = &mut root;
        for frame in stack.iter().take(128) {
            node = node.children.entry(frame).or_default();
            node.count += count;
        }
    }
    let mut html = String::from(
        "<!doctype html><meta charset=utf-8><title>WPR CPU flame graph</title>\
        <style>body{font:14px system-ui;margin:2rem;color:#211912}.row{display:flex}.node{min-width:0}.label{\
        display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;background:#ffc36a;\
        border:1px solid #fff3dc;padding:.2rem}.node:hover>.label{background:#ff994f}</style><h1>WPR CPU samples</h1>",
    );
    render_flame(&mut html, &root);
    html
}

fn render_flame(html: &mut String, node: &Flame<'_>) {
    use std::fmt::Write as _;
    html.push_str("<div class=row>");
    for (frame, child) in &node.children {
        let width = 100.0 * child.count as f64 / node.count as f64;
        let frame = crate::bench::escape(frame);
        let _ = write!(
            html,
            "<div class=node style=\"width:{width:.6}%\"><span class=label title=\"{frame} · {} samples\">{frame}</span>",
            child.count
        );
        if !child.children.is_empty() {
            render_flame(html, child);
        }
        html.push_str("</div>");
    }
    html.push_str("</div>");
}
