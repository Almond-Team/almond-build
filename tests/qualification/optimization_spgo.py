"""Collect and apply a local MSVC SPGO timer trace for the COFF fixture."""

import ctypes
import os
import re
import shutil
from pathlib import Path

from optimization_fixture import fingerprint, identity
from verify_windows import verify_pdb

from almond_build.integrations.conan_graph import read_json, run_logged, write_json
from almond_build.integrations.windows import SetupError


def kernel_logger(xperf, work, env):
    loggers = run_logged([xperf, "-loggers"], None, cwd=work, env=env, timeout=30).stdout
    return re.search(r"^Logger Name\s*:\s*NT Kernel Logger\s*$.*?(?=^Logger Name|\Z)", loggers, re.M | re.S)


def prepare_wpt(xperf, work, env):
    help_text = run_logged([xperf, "-help", "spt"], work / "xperf-spt-installed.log",
                           cwd=work, env=env, timeout=30, check=False)
    if "genspt" in (help_text.stdout + help_text.stderr).lower():
        return xperf
    names = ("perf_lbr.dll", "perf_spt.dll", "perf_hv.dll")
    config = xperf.with_name("perfcore.ini")
    missing = [name for name in (*names, config.name) if not xperf.with_name(name).is_file()]
    if missing:
        raise SetupError(f"WPT lacks the SPGO action and the required files: {', '.join(missing)}.")
    portable = work / "wpt"
    portable.mkdir()
    for path in (xperf, *xperf.parent.glob("*.dll")):
        shutil.copyfile(path, portable / path.name)
    original = config.read_bytes()
    additions = [name.encode("ascii") for name in names if name.encode("ascii") not in original.lower().splitlines()]
    (portable / config.name).write_bytes(original.rstrip() + b"\r\n" + b"\r\n".join(additions) + b"\r\n")
    local = portable / xperf.name
    verified = run_logged([local, "-help", "spt"], work / "xperf-spt-local.log", cwd=portable,
                          env=env, timeout=30, check=False)
    if "genspt" not in (verified.stdout + verified.stderr).lower():
        raise SetupError(f"WPT cannot load the SPT action from the portable copy: {portable}.")
    return local


def record(fixture, build, xperf, work):
    if not ctypes.windll.shell32.IsUserAnAdmin():
        raise SetupError("SPGO timer capture needs an elevated Windows process for xperf.")
    if kernel_logger(xperf, work, fixture.env):
        raise SetupError("NT Kernel Logger is already in use. Finish the active capture before starting SPGO.")
    raw_trace = work / "kernel.etl"
    trace = work / "workload.etl"
    start = [xperf, "-on", "LOADER+PROC_THREAD+PROFILE", "-stackwalk", "profile",
             "-BufferSize", "256", "-MinBuffers", "64", "-MaxBuffers", "128", "-f", raw_trace]
    run_logged(start, work / "xperf-start.log", cwd=work, env=fixture.env, timeout=30)
    try:
        logger = kernel_logger(xperf, work, fixture.env)
        if not logger or str(raw_trace).casefold() not in logger[0].casefold():
            raise SetupError("Cannot establish ownership of the xperf kernel capture.")
        result = fixture.run(build, "typical", 48000, "spgo-training.log")
    finally:
        logger = kernel_logger(xperf, work, fixture.env)
        if logger and str(raw_trace).casefold() in logger[0].casefold():
            run_logged([xperf, "-stop", "-d", trace], work / "xperf-stop.log", cwd=work, env=fixture.env,
                       timeout=60)
    logger = kernel_logger(xperf, work, fixture.env)
    if logger and str(raw_trace).casefold() in logger[0].casefold():
        raise SetupError(f"The fixture's xperf session is still active: {raw_trace}")
    if not trace.is_file() or not trace.stat().st_size:
        raise SetupError(f"xperf did not produce the merged trace: {trace}")
    return trace, result


def capture_profile(fixture, xperf, work):
    executable_name = f"almond-spgo-{identity(str(fixture.root))[:12]}"
    seed = fixture.build("spgo-release", "lto-full", link_flags=("/SPGO",), executable_name=executable_name)
    executable = Path(seed["exe"]["path"])
    trace, trained = record(fixture, seed, xperf, work)
    binding = {
        "release": seed, "main": fingerprint(executable.with_name("main.obj")),
        "seed_spd": fingerprint(executable.with_suffix(".spd")),
        "trace": fingerprint(trace), "training": trained,
        "sampler": {**fingerprint(xperf), "mode": "OS timer (default interval)"},
    }
    capture = {**binding, "identity": identity(binding)}
    write_json(work / "capture.json", capture)
    return capture


def verify_capture(fixture, capture):
    seed = capture["release"]
    if capture["identity"] != identity({key: value for key, value in capture.items() if key != "identity"}):
        raise SetupError("The SPGO capture receipt identity has changed.")
    if any(seed["settings"][name] != fixture.inputs[name] for name in ("configuration", "tools")):
        raise SetupError("The SPGO capture requires the MSVC toolchain and ABI used for the release EXE.")
    for artifact in (seed["exe"], seed["pdb"], seed["archive"], capture["main"], capture["trace"],
                     capture["seed_spd"]):
        path = Path(artifact["path"])
        if not path.is_file() or fingerprint(path)["sha256"] != artifact["sha256"]:
            raise SetupError(f"An SPGO capture input is missing or has changed: {path}")
    executable = Path(seed["exe"]["path"])
    verify_pdb(executable, Path(seed["pdb"]["path"]), fixture.llvm, executable.parent, fixture.env)
    return executable


def qualify_spgo(fixture, xperf, capture_path=None):
    if fixture.compiler != "msvc" or tuple(map(int, fixture.selected["msvc_toolset"].split(".")[:2])) < (14, 51):
        raise SetupError("SPGO requires the MSVC 14.51 or newer toolset.")
    tools = {name: fixture.msvc / f"{name}.exe" for name in ("sptaggregate", "spdconvert")}
    tools["xperf"] = xperf
    missing = [str(path) for path in tools.values() if not path.is_file()]
    if missing:
        raise SetupError(f"SPGO tools are missing: {', '.join(missing)}")
    work = fixture.root / "sample-profile"
    work.mkdir()
    xperf = prepare_wpt(xperf, work, fixture.env)
    tools["active_xperf"] = xperf
    fixture.env["PATH"] = os.pathsep.join([str(xperf.parent), fixture.env.get("PATH", "")])
    capture = read_json(capture_path) if capture_path else capture_profile(fixture, xperf, work)
    executable = verify_capture(fixture, capture)
    trace = Path(capture["trace"]["path"])
    spt = work / "workload.spt"
    aggregate = run_logged([tools["sptaggregate"], "/binary", executable.name, "/etl", trace, spt],
                           work / "sptaggregate.log", cwd=executable.parent, env=fixture.env)
    samples = re.search(r"Used Stack Samples\s*:\s*([\d,]+)", aggregate.stdout + aggregate.stderr, re.IGNORECASE)
    if not samples or not int(samples[1].replace(",", "")) or not spt.is_file():
        raise SetupError(f"No usable stack samples for {executable}. See {work / 'sptaggregate.log'}.")
    spd = work / "workload.spd"
    original = capture["seed_spd"]
    shutil.copyfile(original["path"], spd)
    run_logged([tools["spdconvert"], "/mode:IP", spd, spt], work / "spdconvert.log", cwd=work, env=fixture.env)
    populated = fingerprint(spd)
    if populated["sha256"] == original["sha256"]:
        raise SetupError("SPDConvert did not update the seed SPGO profile.")
    binding = {
        "capture": capture, "tools": {name: fingerprint(path) for name, path in tools.items()},
        "spt": fingerprint(spt), "spd": populated, "seed_spd": original,
        "samples": int(samples[1].replace(",", "")),
    }
    write_json(work / "sample-profile.json", {**binding, "identity": identity(binding)})
    key = identity([capture["identity"], populated["sha256"]])[:16]
    directory = fixture.root / f"spgo-use-{key}"
    directory.mkdir()
    exe = directory / executable.name
    pdb = exe.with_suffix(".pdb")
    next_spd = exe.with_suffix(".spd")
    result = run_logged(
        [*fixture.link, "/LTCG", "/SPGO", f"/SPDIN:{spd}", f"/SPD:{next_spd}", f"/OUT:{exe}", f"/PDB:{pdb}",
         capture["main"]["path"], capture["release"]["archive"]["path"], "kernel32.lib"],
        directory / "link.log", cwd=directory, env=fixture.env,
    )
    log = result.stdout + result.stderr
    if not re.search(r"[1-9]\d* of \d+ profiled functions .* were optimized using profile data", log):
        raise SetupError(f"MSVC did not report using the sample profile. See {directory / 'link.log'}.")
    optimized = {"exe": fingerprint(exe), "pdb": {**verify_pdb(exe, pdb, fixture.llvm, directory, fixture.env),
                                                 **fingerprint(pdb)}, "next_spd": fingerprint(next_spd)}
    replay = fixture.run(optimized, "typical", 320, "replay.log")
    if replay["checksum"] != capture["training"]["checksum"]:
        raise SetupError("SPGO changed the numerical result.")
    return {**binding, "profile_use": optimized, "replay": replay}
