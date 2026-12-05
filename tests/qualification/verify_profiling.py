"""Build a symbolized Windows workload and record a local profiling trace."""

import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from xml.dom import Node, minidom
from xml.parsers.expat import ExpatError

from verify_windows import ROOT, native_commands, verify_pdb

from almond_build.integrations.conan_graph import read_json, run_logged, write_json
from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.tools import DEFAULT_MANIFEST, artifact_sha256, read_manifest
from almond_build.integrations.windows import SetupError, add_windows_arguments

SOURCE = ROOT / "examples/qualification/profiling/workload.cpp"
PHASES = SOURCE.parent / "wpr/qualification-phases.wprp"
PHASE_PROVIDER = "{D431CC5D-7087-497E-A25C-A8D42881D016}"


def build(windows, selected, work, markers):
    executable = work / "almond-profile-example.exe"
    pdb = executable.with_suffix(".pdb")
    obj = executable.with_suffix(".obj")
    compiler, linker, env = native_commands(windows, selected)
    definitions = ["/DALMOND_ETW_PHASES"] if markers else []
    libraries = ["kernel32.lib", *(["advapi32.lib"] if markers else [])]
    run_logged([*compiler, "/EHsc", *definitions, f"/Fo{obj}", SOURCE], work / "compile.log", cwd=work, env=env)
    run_logged([*linker, f"/OUT:{executable}", f"/PDB:{pdb}", obj, *libraries],
               work / "link.log", cwd=work, env=env)
    llvm = Path(windows["clang_cl"]["path"]).parent
    symbol = verify_pdb(executable, pdb, llvm, work, env)
    env["_NT_SYMBOL_PATH"] = str(work)
    result = {"executable": str(executable), "binary_sha256": artifact_sha256(executable), "pdb": symbol,
              "pdb_sha256": artifact_sha256(pdb), "configuration": selected, "etw_markers": markers}
    write_json(work / "profile-binary.json", result)
    return executable, env, result


def system_tool(name, explicit=None):
    path = explicit if explicit else shutil.which(name)
    if not path or not Path(path).is_file():
        raise SetupError(f"{name} is unavailable. Select its installed executable explicitly.")
    return Path(path).resolve()


def record_wpr(args, executable, env, identity):
    work = args.work
    wpr = system_tool("wpr.exe", args.wpr)
    xperf = system_tool("xperf.exe", args.xperf)
    status = run_logged([wpr, "-status"], work / "wpr-before.log")
    if "not recording" not in status.stdout.casefold():
        raise SetupError("WPR has an active session. Choose a time when no recording is active.")
    etl = work / "cpu.etl"
    profiles = ["-start", "CPU"]
    if args.markers:
        profiles += ["-start", f"{PHASES}!AlmondQualificationPhases"]
    run_logged([wpr, *profiles, "-filemode"], work / "wpr-start.log")
    try:
        result = run_logged([executable, args.milliseconds], work / "workload.log", cwd=work, env=env)
    finally:
        stop = run_logged([wpr, "-stop", etl], work / "wpr-stop.log", check=False)
        if stop.returncode:
            run_logged([wpr, "-cancel"], work / "wpr-cancel.log", check=False)
            raise SetupError(f"WPR failed to save its recording. See {work / 'wpr-stop.log'}.")
    status = run_logged([wpr, "-status"], work / "wpr-after.log")
    if "not recording" not in status.stdout.casefold():
        raise SetupError(f"WPR session is still active. See {work / 'wpr-after.log'}.")
    pid = re.search(r"pid=(\d+)", result.stdout)
    if not pid or not etl.is_file():
        raise SetupError(f"Missing workload PID or ETL in {work}.")
    log = work / "cpu-stacks.txt"
    stacks = run_logged([xperf, "-i", etl, "-symbols", "-a", "stack", "-butterfly", 1, "-pid", pid[1],
                         "-event", "Profile"], log, env=env)
    if "almond_profile_hot_loop" not in stacks.stdout:
        raise SetupError(f"Expected a symbolized CPU stack for the fixture. See {log}.")
    receipt = {
        **identity, "trace": str(etl), "trace_sha256": artifact_sha256(etl), "process_id": int(pid[1]),
        "wpr": str(wpr), "xperf": str(xperf), "stacks": str(log),
    }
    if args.markers:
        receipt["markers"] = verify_markers(xperf, etl, pid[1], work)
    write_json(work / "wpr.json", receipt)
    return receipt


def verify_markers(xperf, etl, pid, work):
    log = work / "phases.txt"
    dump = run_logged([xperf, "-i", etl, "-a", "dumper", "-provider", PHASE_PROVIDER, "-add_fieldnames"], log)
    event_names = ["Ready", "ComputationStart", "ComputationEnd"]
    rows = [line.strip() for line in dump.stdout.splitlines()
            if re.search(rf"\({pid}\)|\b{pid}\b", line) and any(event in line for event in event_names)]
    if len(rows) != len(event_names) or not all(event in row for event, row in zip(event_names, rows)):
        raise SetupError(f"Expected ordered readiness and computation events for PID {pid}. See {log}.")
    timestamps = [int(next(csv.reader([row]))[1]) for row in rows]
    if timestamps != sorted(timestamps) or timestamps[1] >= timestamps[2]:
        raise SetupError(f"Invalid timestamps for readiness and computation events. See {log}.")
    return {"dump": str(log), "events": event_names, "rows": rows, "trace_timestamps_us": timestamps,
            "computation_elapsed_us": timestamps[2] - timestamps[1]}


def export_wpa(path, receipt, work):
    exporter = system_tool("wpaexporter.exe", path)
    etl, exe, pdb = (Path(value) for value in (receipt["trace"], receipt["executable"], receipt["pdb"]["path"]))
    for path, digest in [(etl, receipt["trace_sha256"]), (exe, receipt["binary_sha256"]),
                         (pdb, receipt["pdb_sha256"])]:
        if artifact_sha256(path) != digest:
            raise SetupError(f"Trace receipt checksum differs for {path}.")

    template = exporter.parent / "Catalog/AppLaunch.wpaProfile"
    with minidom.parse(str(template)) as profile:
        views = profile.getElementsByTagNameNS("*", "Views")
        graphs = views[0].getElementsByTagNameNS("*", "Graphs") if views else []
        if not graphs:
            raise SetupError(f"Expected graphs in the installed WPA profile {template}.")
        names = {"Breakdown by Process, Thread, Activity, Stack", "By Process"}
        for graph in list(graphs[0].childNodes):
            if graph.nodeType == Node.ELEMENT_NODE and not any(
                preset.getAttribute("Name") in names for preset in graph.getElementsByTagNameNS("*", "Preset")
            ):
                graphs[0].removeChild(graph)
        cpu_profile = work / "cpu.wpaProfile"
        cpu_profile.write_bytes(profile.toxml(encoding="utf-8"))
    env = {**os.environ, "_NT_SYMBOL_PATH": str(pdb.parent)}
    run_logged([exporter, "-i", etl, "-profile", cpu_profile, "-outputfolder", work, "-symbols"],
               work / "export.log", env=env)
    exports = sorted(work.glob("CPU_Usage_*.csv"))
    process = f"{exe.name} ({receipt['process_id']})"
    if len(exports) != 2 or not all(process in path.read_text(encoding="utf-8-sig") for path in exports):
        raise SetupError(f"WPA did not export sampled and precise CPU rows for {process}. See {work}.")
    write_json(work / "wpa.json", {"recording": receipt, "exporter": str(exporter),
                                   "tables": [path.name for path in exports]})


def record_vtune(args, exe, env, identity):
    vtune = system_tool("vtune.exe", args.vtune)
    work = args.work
    result_dir = work / "raw"
    version = run_logged([vtune, "-version"], work / "version.log").stdout.strip()
    run_logged([vtune, "-collect", "hotspots", "-knob", "sampling-mode=sw", "-knob",
                "enable-stack-collection=true", "-result-dir", result_dir, "-search-dir", f"sym={exe.parent}",
                "--", exe, args.milliseconds], work / "collect.log", cwd=work, env=env)
    table = work / "hotspots.csv"
    run_logged([vtune, "-report", "hotspots", "-result-dir", result_dir, "-format", "csv",
                "-report-output", table], work / "report.log", cwd=work, env=env)
    with table.open(encoding="utf-8-sig", newline="") as stream:
        hotspots = list(csv.DictReader(stream, dialect=csv.excel_tab))
    expected = [row for row in hotspots if row.get("Function") == "almond_profile_hot_loop"
                and row.get("Module") == exe.name and row.get("Source File") == SOURCE.name]
    if len(expected) != 1 or float(expected[0]["CPU Time"]) <= 0:
        raise SetupError(f"Expected VTune CPU samples attributed to {SOURCE.name}. See {table}.")
    write_json(work / "vtune.json", {
        **identity, "vtune": str(vtune), "version": version, "sampling": "software",
        "result_dir": str(result_dir), "hotspot": expected[0],
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--compiler", choices=("msvc", "clang-cl"), default="msvc")
    parser.add_argument("--cppstd", choices=(20, 23), type=int, default=20)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--milliseconds", type=int, default=1800)
    parser.add_argument("--wpr", type=Path)
    parser.add_argument("--xperf", type=Path)
    parser.add_argument("--markers", action="store_true", help="Record the fixture's TraceLogging phase events")
    parser.add_argument("--wpaexporter", type=Path, help="Export sampled and precise CPU tables with this WPA")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--build-only", action="store_true")
    mode.add_argument("--vtune", type=Path, help="Record CPU hotspots using an existing Intel VTune installation")
    mode.add_argument("--wpr-receipt", type=Path, help="Export WPA tables from an existing WPR recording")
    args = parser.parse_args()
    if args.wpr_receipt and not args.wpaexporter:
        parser.error("--wpr-receipt requires --wpaexporter")
    try:
        args.work = args.work.resolve()
        args.work.mkdir(parents=True, exist_ok=False)
        if args.wpr_receipt:
            export_wpa(args.wpaexporter, read_json(args.wpr_receipt), args.work)
        else:
            windows = discover_profile_environment(args, read_manifest(args.manifest))
            selected = configuration(windows, args.compiler, args.cppstd, "profile", None)
            exe, env, identity = build(windows, selected, args.work, args.markers)
            if args.vtune:
                record_vtune(args, exe, env, identity)
            elif not args.build_only:
                recording = record_wpr(args, exe, env, identity)
                if args.wpaexporter:
                    export_wpa(args.wpaexporter, recording, args.work)
    except (OSError, ValueError, SetupError, ExpatError, subprocess.SubprocessError) as error:
        print(f"verify-profiling: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
