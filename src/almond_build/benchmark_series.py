"""Compare Google Benchmark repetition data under matching measurement conditions."""

import hashlib
import math
import platform
import random
import re
import statistics
from collections import defaultdict

from almond_build.integrations.tools import artifact_sha256
from almond_build.integrations.windows import SetupError

SCHEMA = 1
NOISE_PERCENT = 1.0
BOOTSTRAP_RESAMPLES = 5000
TIME_UNITS = {"ns": 1.0, "us": 1e3, "ms": 1e6, "s": 1e9}
CONFIGURATION_FIELDS = ("key", "compiler", "compiler_version", "msvc_toolset", "sdk_version", "cppstd",
                        "mode", "crt")
MEASUREMENT_FIELDS = ("kind", "testbed", "cpu", "machine", "os", "builder", "isa", "backend",
                      "benchmark_version", "warmup_seconds", "min_seconds", "repetitions")


def required(data, fields, section):
    missing = [field for field in fields if field not in data or data[field] in (None, "")]
    if missing:
        raise SetupError(f"Missing benchmark metadata in {section}: {', '.join(missing)}.")


def positive(value):
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def valid_cpu_time(value):
    # Windows CPU clock granularity can round a fast repetition to zero.
    return isinstance(value, (int, float)) and math.isfinite(value) and value >= 0


def machine(context):
    cpu = platform.processor() or platform.machine()
    if platform.system() == "Windows":
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            cpu = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    fingerprint = hashlib.sha256(platform.node().casefold().encode("utf-8")).hexdigest()
    return {"cpu": {"name": cpu, "logical_processors": context["num_cpus"]},
            "machine": fingerprint, "os": platform.platform()}


def normalize(raw, selection, binary, measurement):
    context = raw.get("context", {})
    required(context, ("date", "library_version", "num_cpus"), "Google Benchmark context")
    required(selection, CONFIGURATION_FIELDS, "configuration")
    measurement = {**measurement, **machine(context), "benchmark_version": context["library_version"]}
    required(measurement, MEASUREMENT_FIELDS, "measurement")
    groups = defaultdict(list)
    for row in raw.get("benchmarks", []):
        if row.get("run_type") != "iteration":
            continue
        name = row.get("run_name", row.get("name", ""))
        match = re.fullmatch(r"(.+)/size:(\d+)", name)
        if row.get("error_occurred") or not match or row.get("time_unit") not in TIME_UNITS:
            raise SetupError(f"Invalid sized benchmark measurement for {name!r}.")
        scale = TIME_UNITS[row["time_unit"]]
        if not positive(row.get("real_time")) or not valid_cpu_time(row.get("cpu_time")):
            raise SetupError(f"Invalid repetition timings for {name!r}.")
        groups[name].append({
            "operation": match[1], "size": int(match[2]), "threads": row["threads"],
            "index": row["repetition_index"], "iterations": row["iterations"],
            "wall_ns": row["real_time"] * scale, "cpu_ns": row["cpu_time"] * scale,
        })
    series = {"schema": SCHEMA, "date": context["date"], "binary_sha256": artifact_sha256(binary),
              "configuration": {key: selection[key] for key in CONFIGURATION_FIELDS},
              "measurement": measurement, "cases": dict(groups)}
    validate(series)
    return series


def validate(series):
    required(series, ("schema", "date", "binary_sha256", "configuration", "measurement", "cases"), "series")
    if series["schema"] != SCHEMA or not re.fullmatch(r"[a-f0-9]{64}", series["binary_sha256"]):
        raise SetupError("Invalid benchmark schema or binary SHA-256.")
    required(series["configuration"], CONFIGURATION_FIELDS, "configuration")
    measure = series["measurement"]
    required(measure, MEASUREMENT_FIELDS, "measurement")
    repeat = measure["repetitions"]
    minimum = 1 if measure["kind"] == "hosted-smoke" else 2
    if (measure["kind"] not in {"local", "measurement", "hosted-smoke"}
            or type(repeat) is not int or repeat < minimum or not positive(measure["min_seconds"])
            or not positive(measure["warmup_seconds"]) or not series["cases"]):
        raise SetupError("Invalid measurement kind, timing policy, repetition count, or empty suite.")
    for key, rows in series["cases"].items():
        if len(rows) != repeat or [row["index"] for row in rows] != list(range(repeat)):
            raise SetupError(f"Missing or reordered benchmark repetitions for {key}.")
        if any(not positive(row["wall_ns"]) or not valid_cpu_time(row["cpu_ns"])
               or not positive(row["iterations"]) for row in rows):
            raise SetupError(f"Invalid timing or iteration count for {key}.")
        if len({(row["operation"], row["size"], row["threads"]) for row in rows}) != 1:
            raise SetupError(f"Benchmark parameters changed inside {key}.")


def incompatibilities(current, baseline):
    validate(current)
    validate(baseline)
    reasons = []
    if "hosted-smoke" in {current["measurement"]["kind"], baseline["measurement"]["kind"]}:
        reasons.append("hosted smoke cannot establish a performance baseline")
    for section, fields in (("configuration", CONFIGURATION_FIELDS), ("measurement", MEASUREMENT_FIELDS)):
        reasons.extend(f"{section}.{field} differs" for field in fields
                       if current[section][field] != baseline[section][field])
    if current["cases"].keys() != baseline["cases"].keys():
        reasons.append("operation or size set differs")
    for case in current["cases"].keys() & baseline["cases"].keys():
        if any(current["cases"][case][0][key] != baseline["cases"][case][0][key]
               for key in ("operation", "size", "threads")):
            reasons.append(f"{case} parameters differ")
    return reasons


def interval(values):
    endpoints = statistics.quantiles(values, n=40, method="inclusive")
    return [endpoints[0], endpoints[-1]]


def bootstrap_means(values, rng):
    count = len(values)
    return [statistics.fmean(rng.choices(values, k=count)) for _ in range(BOOTSTRAP_RESAMPLES)]


def measures(values, rng):
    mean = statistics.fmean(values)
    variance = statistics.variance(values) if len(values) > 1 else None
    samples = bootstrap_means(values, rng) if len(values) > 1 else []
    return {
        "mean_ns": mean, "std_ns": math.sqrt(variance) if variance is not None else None,
        "variance_ns2": variance, "median_ns": statistics.median(values), "min_ns": min(values),
        "max_ns": max(values), "p95_ns": statistics.quantiles(values, n=20, method="inclusive")[-1]
        if len(values) > 1 else None, "confidence95_ns": interval(samples) if samples else None,
    }, samples


def compare(current, baseline=None):
    validate(current)
    reasons = incompatibilities(current, baseline) if baseline is not None else []
    rng = random.Random(0)
    cases = {}
    for name, rows in current["cases"].items():
        values = [row["wall_ns"] for row in rows]
        result, draws = measures(values, rng)
        result.update(size=rows[0]["size"], operation=rows[0]["operation"], repetitions=len(rows))
        if baseline is not None and not reasons:
            base, base_draws = measures([row["wall_ns"] for row in baseline["cases"][name]], rng)
            delta = 100 * (result["mean_ns"] / base["mean_ns"] - 1)
            lower, upper = interval([100 * (a / b - 1) for a, b in zip(draws, base_draws, strict=True)])
            verdict = "inconclusive"
            if lower > NOISE_PERCENT:
                verdict = "regressed"
            elif upper < -NOISE_PERCENT:
                verdict = "improved"
            elif lower >= -NOISE_PERCENT and upper <= NOISE_PERCENT:
                verdict = "within noise"
            result.update(baseline=base, change={"percent": delta, "confidence95_percent": [lower, upper],
                                                 "verdict": verdict})
        cases[name] = result
    return {"current_date": current["date"], "baseline_date": baseline["date"] if baseline else None,
            "incompatibilities": reasons, "noise_percent": NOISE_PERCENT, "cases": cases}
