"""Verify optional Tracy packages and record zones from the Windows test workload."""

import argparse
import csv
import io
import json
import re
import socket
import statistics
import subprocess
import sys
from pathlib import Path

from verify_windows import ROOT, verify_pdb

from almond_build.integrations.conan_graph import Conan, graph_error, package_records, profiles, read_json, run_logged, write_json
from almond_build.integrations.tools import artifact_sha256
from almond_build.integrations.windows import SetupError


SOURCE = ROOT / "examples/qualification/profiling"
PACKAGE = "almond-profile-qualification/0.1.0"
FRAMES = 128


def create_package(conan, args, selection, enabled):
    work = args.work
    tag = "tracy" if enabled else "plain"
    result = conan.run(
        "create", SOURCE, *profiles(args.profile_dir), "--lockfile", SOURCE / "conan.lock",
        "-o:h", f"almond-profile-qualification/*:tracy={'True' if enabled else 'False'}",
        "--build=missing", "--format=json", "--no-remote" if args.offline else "--remote=conancenter",
        log=work / f"create-{tag}.log",
    )
    (work / f"graph-{tag}.json").write_text(result.stdout, encoding="utf-8")
    graph = read_json(work / f"graph-{tag}.json")
    rows = package_records(graph)
    app = [row for row in rows if row["reference"] == PACKAGE and row["full_reference"]]
    client = [row for row in rows if row["reference"] == "tracy/0.14.1" and row["full_reference"]]
    if graph_error(graph) or len(app) != 1 or bool(client) != enabled:
        raise SetupError(f"Unqualified Tracy package graph. See {work / f'graph-{tag}.json'}.")
    package_folder = Path(conan.run("cache", "path", app[0]["full_reference"]).stdout.strip())
    binary = package_folder / "bin/almond-tracy-probe.exe"
    pdb = binary.with_suffix(".pdb")
    symbols = verify_pdb(binary, pdb, Path(selection["llvm_dir"]), work, conan.env)
    return binary, {
        "application": app[0], "tracy_client": client[0] if client else None, "binary": str(binary),
        "binary_sha256": artifact_sha256(binary), "pdb": symbols, "pdb_sha256": artifact_sha256(pdb),
    }


def result_values(output):
    match = re.search(r"frames=(\d+) calls=(\d+) checksum=(\d+) elapsed_ns=(\d+)", output)
    if not match:
        raise SetupError("Tracy fixture did not report complete workload counters.")
    frames, calls, checksum, elapsed = map(int, match.groups())
    if frames != FRAMES or calls != 2 * frames or elapsed <= 0:
        raise SetupError("Unexpected workload counters in the Tracy fixture.")
    return {"frames": frames, "calls": calls, "checksum": checksum, "elapsed_ns": elapsed}


def capture(args, binary):
    work = args.work
    collector = args.tracy_dir / "tracy-capture.exe"
    exporter = args.tracy_dir / "tracy-csvexport.exe"
    trace = work / "qualification.tracy"
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    command = [binary, str(FRAMES), "--capture"]
    with subprocess.Popen(command, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          env={**args.env, "TRACY_PORT": str(port)}) as child:
        try:
            run_logged([collector, "-o", trace, "-a", "127.0.0.1", "-p", port, "-s", 12], work / "capture.log",
                       cwd=work, env=args.env, timeout=30)
            output, _ = child.communicate(timeout=15)
            decoded = output.decode("utf-8", errors="replace")
            (work / "tracy-run.log").write_text(decoded, encoding="utf-8")
            if child.returncode:
                raise SetupError(f"The Tracy fixture exited with {child.returncode}. See {work / 'tracy-run.log'}.")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=15)
    counters = result_values(decoded)
    events = run_logged([exporter, "-u", "-f", "SumSquares", trace], work / "zones.csv", cwd=work, env=args.env)
    rows = list(csv.DictReader(io.StringIO(events.stdout)))
    durations = [int(row["exec_time_ns"]) for row in rows if row.get("name") == "SumSquares"]
    if len(durations) != counters["calls"] or min(durations) <= 0:
        raise SetupError(f"Expected {counters['calls']} timed SumSquares calls. See {work / 'zones.csv'}.")
    return {"trace": str(trace), "sha256": artifact_sha256(trace), **counters, "zone_count": len(durations),
            "zone_total_ns": sum(durations), "zone_mean_ns": statistics.mean(durations)}


def verify(args):
    selection = read_json(args.profile_dir / "selection.json")
    if selection["mode"] != "profile" or not args.llvm_dir.is_dir():
        raise SetupError("Select the Windows profile mode and the LLVM tool directory to verify PDB files.")
    selection["llvm_dir"] = str(args.llvm_dir)
    conan = Conan(args.conan_home or args.work / "c", xmake_root=args.work / "xg")
    conan.run("export", ROOT / "conan/almond-build", "--no-remote", log=args.work / "export.log")
    args.env = conan.env
    profiled, tracy = create_package(conan, args, selection, True)
    ordinary, plain = create_package(conan, args, selection, False)
    if tracy["application"]["package_id"] == plain["application"]["package_id"]:
        raise SetupError("Tracy and the ordinary build have identical Conan package IDs.")
    captured = capture(args, profiled)
    if args.inspector:
        decoded = run_logged([args.inspector.resolve(), captured["trace"]], args.work / "trace-events.log",
                             cwd=args.work, env=args.env)
        counters = json.loads(decoded.stdout)
        if (counters["frames"] != FRAMES or counters["allocations"] != captured["zone_count"]
                or counters["frees"] != counters["allocations"] or not counters["lock_events"]):
            raise SetupError(f"Tracy did not record the expected frames, allocations or locks. See {args.work}.")
        captured["events"] = counters
    measurements = {}
    for label, binary in (("plain", ordinary), ("tracy-disconnected", profiled)):
        measurements[label] = []
        for index in range(3):
            run = run_logged([binary, FRAMES], args.work / f"{label}-{index}.log", cwd=args.work, env=args.env)
            counters = result_values(run.stdout)
            if counters["checksum"] != captured["checksum"]:
                raise SetupError(f"{label} changed the fixed workload.")
            measurements[label].append(counters["elapsed_ns"])
    baseline = statistics.median(measurements["plain"])
    write_json(args.work / "tracy.json", {
        "configuration": selection["key"], "plain": plain, "instrumented": tracy, "capture": captured,
        "elapsed_ns": measurements, "tracy_disconnected_vs_plain_percent":
            100 * (statistics.median(measurements["tracy-disconnected"]) / baseline - 1),
        "tracy_captured_vs_plain_percent": 100 * (captured["elapsed_ns"] / baseline - 1),
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--profile-dir", type=Path, required=True)
    parser.add_argument("--tracy-dir", type=Path, required=True)
    parser.add_argument("--llvm-dir", type=Path, required=True)
    parser.add_argument("--inspector", type=Path, help="Local trace inspector linked to TracyServer 0.14.1")
    parser.add_argument("--conan-home", type=Path)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    try:
        for name in ("work", "profile_dir", "tracy_dir", "llvm_dir"):
            setattr(args, name, getattr(args, name).resolve())
        args.work.mkdir(parents=True, exist_ok=False)
        verify(args)
    except (OSError, ValueError, SetupError, subprocess.SubprocessError) as error:
        print(f"verify-tracy: {error}", file=sys.stderr)
        return 1
    print(args.work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
