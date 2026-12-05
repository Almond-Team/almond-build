"""Qualify Windows compile traces, LLVM binary inspection and LLDB on small fixtures."""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tarfile
import uuid
import zipfile
from pathlib import Path

from verify_release import LIBRARY
from verify_windows import ROOT, native_commands, verify_pdb

from almond_build.integrations.configuration import configuration, discover_profile_environment
from almond_build.integrations.conan_graph import read_json, run_logged, write_json
from almond_build.integrations.tools import DEFAULT_CACHE, DEFAULT_MANIFEST, artifact_sha256, read_manifest, resolve_tool
from almond_build.integrations.windows import SetupError, add_windows_arguments


FIXTURE = ROOT / "examples/qualification/compiler-tools"
SYMBOL = "?weighted_sum@release_fixture@almond@@YAMMM@Z"


def verify_binary_tools(llvm, release, work):
    binary = release / "runtime" / LIBRARY
    symbol_record = read_json(release / "symbols.json")[LIBRARY]
    pdb = work / Path(symbol_record["pdb"]["path"]).name
    with zipfile.ZipFile(release / "symbols.zip") as symbols:
        pdb.write_bytes(symbols.read(pdb.name))
    for path, key in ((binary, "binary_sha256"), (pdb, "pdb_sha256")):
        if artifact_sha256(path) != symbol_record[key]:
            raise SetupError(f"The release manifest does not match {path}.")

    import_lib = work / Path(LIBRARY).with_suffix(".lib").name
    with tarfile.open(release / "packages.tgz") as packages:
        members = [member for member in packages.getmembers() if member.isfile()
                   and member.name.endswith(f"/p/lib/{import_lib.name}")]
        if len(members) != 1:
            raise SetupError(f"Expected exactly one {import_lib.name} in the Conan archive.")
        with packages.extractfile(members[0]) as source, import_lib.open("wb") as target:
            shutil.copyfileobj(source, target)

    assembly = run_logged(
        [llvm / "llvm-objdump.exe", "-d", "--no-show-raw-insn", "--x86-asm-syntax=intel", binary],
        work / "objdump.log",
    ).stdout
    _, label, body = assembly.partition(f"<{SYMBOL}>:\n")
    if not label:
        raise SetupError("llvm-objdump omitted the weighted_sum export.")
    instructions = []
    for line in body.splitlines():
        instruction = line.partition("#")[0].partition(":")[2].strip()
        if not instruction or instruction.startswith(("call", "jmp", "ret")):
            break
        instructions.append(instruction)
    if not any(re.fullmatch(r"movss\s+dword ptr \[rsp \+ 0x[0-9a-f]+\], xmm0", op) for op in instructions):
        raise SetupError("The weighted_sum prologue did not store its first float argument with movss.")

    imports = run_logged([llvm / "llvm-readobj.exe", "--coff-imports", binary], work / "readobj.log").stdout
    if not re.search(r"Name: openblas\.dll\s+[^}]*Symbol: cblas_sdot \(", imports):
        raise SetupError("The DLL does not import cblas_sdot from OpenBLAS.")
    symbols = run_logged([llvm / "llvm-nm.exe", "--defined-only", import_lib], work / "nm.log").stdout
    if f"__imp_{SYMBOL}" not in symbols:
        raise SetupError("llvm-nm omitted the expected import-library symbol.")

    sizes = run_logged([llvm / "llvm-size.exe", "--format=sysv", binary], work / "size.log").stdout
    sections = {name: int(size) for name, size in re.findall(r"^(\.\w+)\s+(\d+)\s+\d+$", sizes, re.MULTILINE)}
    if not sections.get(".text") or not sections.get(".rdata"):
        raise SetupError("llvm-size omitted code and read-only data sections.")
    block = work / "weighted-sum-prologue.s"
    block.write_text(".intel_syntax noprefix\n" + "\n".join(instructions) + "\n", encoding="utf-8")
    estimate = run_logged(
        [llvm / "llvm-mca.exe", "-mtriple=x86_64-pc-windows-msvc", "-mcpu=skylake", "-iterations=100", block],
        work / "mca.log",
    ).stdout
    throughput = re.search(r"Block RThroughput:\s*(\d+(?:\.\d+)?)", estimate)
    if not throughput or float(throughput[1]) <= 0:
        raise SetupError("llvm-mca omitted the modelled block throughput.")
    identity = verify_pdb(binary, pdb, llvm, work, os.environ)
    if any(identity[key] != symbol_record["pdb"][key] for key in ("guid", "age")):
        raise SetupError("PDB GUID or age differs from the release symbol record.")
    run_logged([llvm / "llvm-pdbutil.exe", "dump", "-summary", pdb], work / "pdb-summary.log")
    write_json(work / "binary-tools.json", {
        "dll": str(binary), "dll_sha256": symbol_record["binary_sha256"], "import_library": str(import_lib),
        "instruction": "movss", "import": "openblas.dll!cblas_sdot", "symbol": f"__imp_{SYMBOL}",
        "sections_bytes": sections, "pdb": identity,
        "mca": {"cpu_model": "skylake", "instructions": len(instructions),
                "block_reciprocal_throughput_cycles": float(throughput[1]), "input": block.name},
    })


def verify_xmake_trace(args, windows, work):
    entry = read_manifest(args.manifest)["tools"]["xmake"]
    tool = resolve_tool("xmake", entry, DEFAULT_CACHE, args.xmake)
    if not tool["path"]:
        raise SetupError("\n".join(tool["diagnostics"]))
    source = work / "project/examples/qualification/compiler-tools"
    shutil.copytree(FIXTURE, source)
    rules = work / "project/xmake/rules"
    rules.mkdir(parents=True)
    shutil.copyfile(ROOT / "xmake/rules/compile_trace.lua", rules / "compile_trace.lua")
    selected = configuration(windows, "clang-cl", 20, "debug", None)
    _, linker, env = native_commands(windows, selected)
    env.update(XMAKE_CONFIGDIR=str(work / "config"), XMAKE_GLOBALDIR=str(work / "global"),
               LIB=os.pathsep.join(flag.removeprefix("/LIBPATH:") for flag in linker if flag.startswith("/LIBPATH:")))
    xmake = tool["path"]
    run_logged([
        xmake, "f", "-y", "--plat=windows", "--arch=x64", "--toolchain=clang-cl", "--mode=debug",
        f"--vs_toolset={selected['msvc_toolset']}", f"--vs_sdkver={selected['sdk_version']}",
        f"--cc={selected['compiler_path']}", f"--cxx={selected['compiler_path']}",
        f"--ld={selected['linker_path']}", "--almond_trace_target=compile_probe",
    ], work / "configure.log", cwd=source, env=env)
    build = run_logged([xmake, "build", "-y", "-v"], work / "build.log", cwd=source, env=env).stdout
    output = source / "build"
    traces = list(output.rglob("*.json"))
    if len(traces) != 1 or "compile_probe" not in traces[0].name or "independent.cpp" not in build:
        raise SetupError("Expected one clang time trace for compile_probe and an untraced sibling build.")
    trace = traces[0]
    data = read_json(trace)
    events = data["traceEvents"]
    # Perfetto treats a thread_name metadata event with an empty name as a parser error.
    data["traceEvents"] = [event for event in events if not (
        event.get("ph") == "M" and event.get("name") == "thread_name" and not event.get("args", {}).get("name")
    )]
    perfetto_trace = work / "compile-probe.perfetto.json"
    write_json(perfetto_trace, data)
    result = run_logged([
        args.trace_processor.resolve(), "query", perfetto_trace,
        "SELECT name, dur, EXTRACT_ARG(arg_set_id, 'args.detail') AS source "
        "FROM slice WHERE source LIKE '%compile_probe.cpp' AND dur > 0 "
        "AND NOT EXISTS (SELECT 1 FROM stats WHERE severity = 'error' AND value != 0)",
    ], work / "perfetto.log")
    if "compile_probe.cpp" not in result.stdout:
        raise SetupError("Perfetto did not read an error-free timed slice for the selected source.")
    write_json(work / "clang-trace.json", {
        "configuration": selected, "target": "compile_probe", "source": str(source / "compile_probe.cpp"),
        "trace": str(trace), "perfetto_trace": str(perfetto_trace), "analyzer": str(args.trace_processor),
        "empty_thread_names_dropped": len(events) - len(data["traceEvents"]), "sibling_traced": False,
    })


def verify_build_insights(windows, work):
    selected = configuration(windows, "msvc", 20, "debug", None)
    compiler, _, env = native_commands(windows, selected)
    vcperf = Path(selected["compiler_path"]).with_name("vcperf.exe")
    session = f"AlmondCompile-{uuid.uuid4().hex}"
    interface = FIXTURE / "cache_probe.cppm"
    bmi = work / "cache_probe.ifc"
    raw = work / "raw.etl"
    started = run_logged([vcperf, "/start", "/noadmin", "/level3", session], work / "start.log", timeout=60)
    try:
        run_logged([*compiler, "/EHsc", f"/Fo{work / 'compile_probe.obj'}", FIXTURE / "compile_probe.cpp"],
                   work / "compile.log", cwd=work, env=env, timeout=60)
        run_logged([*compiler, "/interface", "/TP", "/ifcOutput", bmi, f"/Fo{work / 'cache_probe.obj'}", interface],
                   work / "module-compile.log", cwd=work, env=env, timeout=60)
    finally:
        run_logged([vcperf, "/stopnoanalyze", session, raw], work / "stop.log", timeout=60)

    trace = work / "msvc-compile.json"
    run_logged([vcperf, "/analyze", "/templates", raw, "/timetrace", trace], work / "timetrace.log")
    run_logged([vcperf, "/analyze", "/templates", raw, work / "msvc-compile.etl"], work / "etl.log")
    data = read_json(trace)
    events = data["traceEvents"] if isinstance(data, dict) else data
    module_events = [event for event in events if str(event.get("name", "")).lower().endswith(interface.name)
                     and event.get("ph") in ("B", "X") and "ts" in event]
    if not module_events or not bmi.stat().st_size:
        raise SetupError("The Build Insights trace did not contain the compiled module interface action.")
    write_json(work / "build-insights.json", {
        "configuration": selected, "vcperf": str(vcperf), "session": session,
        "vcperf_banner": started.stdout.splitlines()[0], "module_events": module_events,
        "ifc_sha256": artifact_sha256(bmi), "trace": trace.name, "wpa_trace": "msvc-compile.etl",
    })


def verify_lldb(args, windows, work):
    selected = configuration(windows, "clang-cl", 20, "debug", None)
    compiler, linker, env = native_commands(windows, selected)
    obj, exe = work / "compile_probe.obj", work / "compile_probe.exe"
    pdb = exe.with_suffix(".pdb")
    run_logged([*compiler, "/EHsc", f"/Fo{obj}", FIXTURE / "compile_probe.cpp"],
               work / "compile.log", cwd=work, env=env)
    run_logged([*linker, f"/OUT:{exe}", f"/PDB:{pdb}", obj, "kernel32.lib"],
               work / "link.log", cwd=work, env=env)
    llvm = Path(selected["compiler_path"]).parent
    identity = verify_pdb(exe, pdb, llvm, work, env)
    python_dir = args.python_dir.resolve()
    if not (python_dir / "python3.dll").is_file():
        raise SetupError(f"No Python runtime DLL in {python_dir}. Use --python-dir for this LLDB installation.")
    env["PATH"] = os.pathsep.join((str(python_dir), str(llvm), env.get("PATH", "")))
    lldb = llvm / "lldb.exe"
    version = run_logged([lldb, "--version"], work / "lldb-version.log", cwd=work, env=env).stdout
    lines = (FIXTURE / "compile_probe.cpp").read_text(encoding="utf-8").splitlines()
    break_line = next((index for index, line in enumerate(lines, start=1)
                       if line.strip() == "const int result = value + 5;"), None)
    if break_line is None:
        raise SetupError("The LLDB fixture no longer has the expected breakpoint statement.")
    result = run_logged([
        lldb, "--no-lldbinit", "--batch", "-o", f"breakpoint set --file compile_probe.cpp --line {break_line}",
        "-o", "run", "-o", "frame variable value", "-o", "thread backtrace", "-o", "continue", exe,
    ], work / "lldb.log", cwd=work, env=env, timeout=60).stdout
    if not all(token in result for token in ("stop reason = breakpoint", "almond_tool_probe", "value = 37",
                                             "compile_probe=42", "exited with status = 0")):
        raise SetupError(f"LLDB did not observe the expected source breakpoint and stack. See {work / 'lldb.log'}.")
    write_json(work / "lldb.json", {
        "configuration": selected, "version": version.splitlines()[0], "pdb": identity,
        "breakpoint": "almond_tool_probe", "source_line": break_line, "local_value": 37, "result": 42,
        "python_directory": str(python_dir),
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_windows_arguments(parser)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    pe = actions.add_parser("pe")
    pe.add_argument("--release", type=Path, required=True)
    trace = actions.add_parser("trace")
    trace.add_argument("--xmake", type=Path)
    trace.add_argument("--trace-processor", type=Path, required=True)
    actions.add_parser("build-insights")
    debug = actions.add_parser("lldb")
    debug.add_argument("--python-dir", type=Path, default=Path(sys.base_prefix))
    args = parser.parse_args()
    try:
        windows = discover_profile_environment(args, read_manifest(args.manifest))
        work = args.work.resolve()
        work.mkdir(parents=True)
        if args.action == "pe":
            verify_binary_tools(Path(windows["clang_cl"]["path"]).parent, args.release.resolve(), work)
        elif args.action == "trace":
            verify_xmake_trace(args, windows, work)
        elif args.action == "build-insights":
            verify_build_insights(windows, work)
        else:
            verify_lldb(args, windows, work)
    except (OSError, KeyError, ValueError, tarfile.TarError, zipfile.BadZipFile, SetupError,
            subprocess.SubprocessError) as error:
        print(f"verify-compiler-tools: {error}", file=sys.stderr)
        return 1
    print(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
