"""Analyze sampled CPU stacks and thread waits from a Windows WPR recording."""

import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

from almond_build.integrations.configuration import write_text
from almond_build.integrations.conan_graph import read_json, write_json
from almond_build.integrations.tools import artifact_sha256
from almond_build.integrations.windows import SetupError
from .benchmarks import plotly_cache

SPEEDSCOPE_SCHEMA = "https://www.speedscope.app/file-format-schema.json"


def event_rows(stream, pid):
    process = re.compile(rf"\(\s*{pid}\)")
    for line in stream:
        event = line.partition(",")[0].strip()
        if event == "Stack" or (
            event in {"SampledProfile", "CSwitch", "ReadyThread"} and process.search(line)
        ):
            yield [field.strip() for field in next(csv.reader([line], skipinitialspace=True))]
        else:
            yield ()


def samples_and_waits(stream, pid):
    target = re.compile(rf"\(\s*{pid}\)$")
    samples, intervals = [], []
    pending = {}
    sample = None
    for row in event_rows(stream, pid):
        if sample is not None and row and row[0] == "Stack":
            if (int(row[1]), int(row[2])) == (sample["ts"], sample["tid"]):
                sample["frames"].append(row[5])
                continue
        if sample is not None:
            sample["frames"] = list(reversed(sample["frames"])) or [sample["leaf"]]
            samples.append(sample)
            sample = None
        if not row:
            continue
        event = row[0]
        if event == "SampledProfile" and target.search(row[2]):
            sample = {"ts": int(row[1]), "tid": int(row[3]), "leaf": row[7], "weight": int(row[8]),
                      "frames": []}
        elif event == "ReadyThread" and target.search(row[4]):
            entry = pending.get(int(row[5]))
            if entry and entry["ready"] is None:
                entry["ready"] = int(row[1])
        elif event == "CSwitch":
            timestamp = int(row[1])
            if target.search(row[2]) and (entry := pending.pop(int(row[3]), None)):
                entry["end"] = timestamp
                intervals.append(entry)
            if target.search(row[8]):
                thread = int(row[9])
                pending[thread] = {"tid": thread, "start": timestamp, "ready": None,
                                   "state": row[12], "reason": row[13]}
    if sample is not None:
        sample["frames"] = list(reversed(sample["frames"])) or [sample["leaf"]]
        samples.append(sample)
    if not samples or any(sample["weight"] <= 0 for sample in samples):
        raise SetupError(f"No valid sampled stacks for PID {pid}.")
    return samples, intervals


def extract(xperf, trace, pid, symbols, directory):
    with (directory / "xperf.log").open("w", encoding="utf-8") as log:
        with subprocess.Popen([xperf, "-i", trace, "-symbols", "-a", "dumper", "-stacktimeshifting"],
                              stdout=subprocess.PIPE, stderr=log, encoding="utf-8", errors="replace",
                              env=os.environ | {"_NT_SYMBOL_PATH": str(symbols)}) as process:
            try:
                result = samples_and_waits(process.stdout, pid)
                if process.wait(timeout=30):
                    raise SetupError(f"xperf failed to read {trace}. See {log.name}.")
                return result
            finally:
                if process.poll() is None:
                    process.kill()


def summarize(samples, intervals):
    self_hits, total_hits, waits, ready, unclassified = Counter(), Counter(), Counter(), Counter(), Counter()
    stacks = Counter()
    for sample in samples:
        frames, weight = sample["frames"], sample["weight"]
        self_hits[frames[-1]] += weight
        total_hits.update({frame: weight for frame in set(frames)})
        stacks[tuple(frames)] += weight
    for entry in intervals:
        start, end = entry["start"], entry["end"]
        if entry["ready"] is not None and start <= entry["ready"] <= end:
            waits[entry["reason"]] += entry["ready"] - start
            ready[entry["tid"]] += end - entry["ready"]
        elif entry["state"] == "Ready":
            ready[entry["tid"]] += end - start
        else:
            unclassified[entry["reason"]] += end - start
    hits = sum(self_hits.values())
    hottest = [{"function": frame, "self_samples": self_hits[frame], "total_samples": count,
                "self_percent": 100 * self_hits[frame] / hits, "total_percent": 100 * count / hits}
               for frame, count in sorted(total_hits.items(), key=lambda row: (-self_hits[row[0]], -row[1], row[0]))]
    return {"cpu_samples": hits, "functions": hottest, "blocked_us": dict(waits),
            "ready_us_by_thread": dict(ready), "off_cpu_without_ready_us": dict(unclassified)}, stacks


def speedscope(samples, output):
    names = dict.fromkeys(frame for sample in samples for frame in sample["frames"])
    frames = {name: index for index, name in enumerate(names)}
    grouped = {}
    for sample in samples:
        grouped.setdefault(sample["tid"], []).append(sample)
    profiles = []
    for tid, thread in grouped.items():
        profiles.append({"type": "sampled", "name": f"Thread {tid}", "unit": "none", "startValue": 0,
                         "endValue": sum(row["weight"] for row in thread),
                         "samples": [[frames[frame] for frame in row["frames"]] for row in thread],
                         "weights": [row["weight"] for row in thread]})
    write_json(output, {"$schema": SPEEDSCOPE_SCHEMA, "shared": {"frames": [{"name": name} for name in frames]},
                        "profiles": profiles, "activeProfileIndex": 0, "name": "WPR CPU samples"})


def perfetto(samples, intervals, pid, output):
    events = [
        {"name": row["frames"][-1], "ph": "i", "s": "t", "cat": "cpu-sample", "pid": pid, "tid": row["tid"],
         "ts": row["ts"], "args": {"stack": " → ".join(row["frames"]), "samples": row["weight"]}}
        for row in samples
    ]
    for row in intervals:
        end = row["end"]
        if row["ready"] is not None and row["start"] <= row["ready"] <= end:
            end = row["ready"]
            if row["end"] > end:
                events.append({"name": "Ready to run", "cat": "ready", "ph": "X", "pid": pid, "tid": row["tid"],
                               "ts": end, "dur": row["end"] - end})
        if end > row["start"]:
            events.append({"name": row["reason"], "cat": "off-cpu", "ph": "X", "pid": pid, "tid": row["tid"],
                           "ts": row["start"], "dur": end - row["start"]})
    write_json(output, {"traceEvents": sorted(events, key=lambda event: event["ts"])})


def flamegraph(stacks, output):
    directory = plotly_cache()
    if not (directory / "plotly").is_dir():
        raise SetupError("Prepare the local Plotly cache with scripts/benchmarks.py prepare-report.")
    sys.path.insert(0, str(directory))
    try:
        from plotly.graph_objects import Figure, Icicle
        from plotly.io import to_html

        weights = Counter({(): sum(stacks.values())})
        for stack, count in stacks.items():
            for depth in range(1, len(stack) + 1):
                weights[stack[:depth]] += count
        ids = {frames: str(index) for index, frames in enumerate(weights)}
        figure = Figure(Icicle(ids=[ids[key] for key in weights],
                               labels=[key[-1] if key else "CPU samples" for key in weights],
                               parents=[ids[key[:-1]] if key else "" for key in weights],
                               values=list(weights.values()), branchvalues="total",
                               tiling={"orientation": "v"}, hovertemplate="%{label}<br>%{value} samples<extra></extra>"))
        figure.update_layout(title="WPR CPU flame graph", template="plotly_white", height=720)
        write_text(output, to_html(figure, full_html=True, include_plotlyjs=True, config={"responsive": True}))
    finally:
        sys.path.remove(str(directory))


def analyze(record, output, xperf, with_html):
    identity = read_json(record)
    trace, executable, pdb = (Path(identity["trace"]), Path(identity["executable"]),
                              Path(identity["pdb"]["path"]))
    for path, digest in ((trace, identity["trace_sha256"]), (executable, identity["binary_sha256"]),
                         (pdb, identity["pdb_sha256"])):
        if artifact_sha256(path) != digest:
            raise SetupError(f"Profile artifact identity changed: {path}")
    tool = xperf or shutil.which("xperf.exe")
    if not tool:
        raise SetupError("Select xperf from Windows Performance Toolkit.")
    output.mkdir(parents=True, exist_ok=False)
    pid = identity["process_id"]
    samples, waits = extract(tool, trace, pid, pdb.parent, output)
    report, stacks = summarize(samples, waits)
    write_json(output / "hotspots.json", {"record": identity, **report})
    write_text(output / "stacks.folded", "".join(
        f"{';'.join(frame.replace(';', ':') for frame in stack)} {count}\n" for stack, count in stacks.items()
    ))
    speedscope(samples, output / "cpu.speedscope.json")
    perfetto(samples, waits, pid, output / "windows.perfetto.json")
    if with_html:
        flamegraph(stacks, output / "flamegraph.html")
    for row in report["functions"][:12]:
        print(f"{row['self_percent']:6.1f}% self  {row['total_percent']:6.1f}% total  {row['function']}")
    for reason, duration in sorted(report["blocked_us"].items(), key=lambda row: -row[1]):
        print(f"{duration / 1000:10.3f} ms blocked  {reason}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", type=Path, required=True, help="wpr.json linked to the ETL, EXE and PDB")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--xperf", type=Path)
    parser.add_argument("--html", action="store_true")
    args = parser.parse_args()
    try:
        analyze(args.record, args.output, args.xperf, args.html)
    except (OSError, ValueError, IndexError, KeyError, SetupError, subprocess.SubprocessError) as error:
        print(f"profile-report: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
