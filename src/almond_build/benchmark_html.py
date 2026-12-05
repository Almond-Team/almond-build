"""Render a self-contained Plotly report from local benchmark repetitions."""

import html
import json

from almond_build.integrations.configuration import write_text


def number(value, suffix=""):
    return "—" if value is None else f"{value:.3f}{suffix}"


def bounds(values, suffix=""):
    if not values:
        return "—"
    return f"{number(values[0], suffix)} to {number(values[1], suffix)}"


def render(path, current, baseline, summary):
    from plotly import graph_objects as go
    from plotly.io import to_html

    scale, samples, distributions, changes = (go.Figure() for _ in range(4))
    comparable = baseline is not None and not summary["incompatibilities"]
    table = []
    for name, result in summary["cases"].items():
        shift = result.get("change", {})
        values = (
            name, result["repetitions"], number(result["mean_ns"]), number(result["std_ns"]),
            number(result["variance_ns2"]), number(result["median_ns"]), number(result["p95_ns"]),
            number(result["min_ns"]), number(result["max_ns"]), bounds(result["confidence95_ns"]),
            number(shift.get("percent"), "%"), bounds(shift.get("confidence95_percent"), "%"),
            shift.get("verdict", "—"),
        )
        table.append("<tr>" + "".join(f"<td>{html.escape(str(item))}</td>" for item in values) + "</tr>")
        rows = current["cases"][name]
        samples.add_scatter(x=[row["index"] + 1 for row in rows], y=[row["wall_ns"] for row in rows],
                            name=name, mode="lines+markers")
        distributions.add_violin(x=[name] * len(rows), y=[row["wall_ns"] for row in rows],
                                 name="Current", legendgroup="current", showlegend=not distributions.data,
                                 marker_color="#2458a6", box_visible=True, meanline_visible=True, points="all")
        if comparable:
            base_rows = baseline["cases"][name]
            distributions.add_violin(x=[name] * len(base_rows), y=[row["wall_ns"] for row in base_rows],
                                     name="Baseline", legendgroup="baseline", showlegend=len(distributions.data) == 1,
                                     marker_color="#667085", box_visible=True, meanline_visible=True, points="all")
            lo, hi = shift["confidence95_percent"]
            center = shift["percent"]
            changes.add_scatter(x=[name], y=[center], name=name, mode="markers",
                                error_y={"array": [max(0, hi - center)], "arrayminus": [max(0, center - lo)]})
    for operation in dict.fromkeys(result["operation"] for result in summary["cases"].values()):
        group = sorted((result for result in summary["cases"].values() if result["operation"] == operation),
                       key=lambda result: result["size"])
        scale.add_scatter(x=[result["size"] for result in group], y=[result["mean_ns"] for result in group],
                          name=operation, mode="lines+markers")
        if comparable:
            scale.add_scatter(x=[result["size"] for result in group],
                              y=[result["baseline"]["mean_ns"] for result in group],
                              name=f"{operation} baseline", mode="lines+markers", line={"dash": "dash"})
    scale.update_layout(title="Latency by input size", xaxis_title="Elements", yaxis_title="Wall time (ns/op)")
    samples.update_layout(title="Repetition sequence", xaxis_title="Repetition", yaxis_title="Wall time (ns/op)")
    distributions.update_layout(title="Latency distribution", yaxis_title="Wall time (ns/op)", violinmode="group")
    changes.update_layout(title="Change against baseline with 95% confidence intervals", yaxis_title="Change (%)")
    changes.add_hrect(y0=-summary["noise_percent"], y1=summary["noise_percent"], fillcolor="#b7c9df",
                      opacity=0.25, line_width=0)
    charts = [scale, samples, distributions, *([changes] if comparable else [])]
    figures = []
    for index, figure in enumerate(charts):
        figure.update_layout(template="plotly_white", margin={"t": 60, "b": 62, "l": 60, "r": 30})
        figures.append(to_html(figure, full_html=False, include_plotlyjs=index == 0,
                               config={"responsive": True, "displaylogo": False}))
    incompatibilities = "".join(f"<li>{html.escape(reason)}</li>" for reason in summary["incompatibilities"])
    context = {key: value for key, value in current.items() if key != "cases"}
    if baseline:
        context["baseline"] = {key: value for key, value in baseline.items() if key != "cases"}
    headings = ("Benchmark", "Repeats", "Mean ns/op", "Std ns/op", "Variance ns²/op²",
                "Median ns/op", "P95 ns/op", "Min ns/op", "Max ns/op", "95% mean CI", "Change",
                "95% change CI", "Result")
    columns = "".join(f"<th scope='col'>{column}</th>" for column in headings)
    write_text(path, f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Almond benchmark report</title>
<style>
body {{max-width: 90rem; margin: 2rem auto; padding: 0 1.25rem; font: 16px system-ui; color: #17213a}}
section {{margin-block: 2rem}} .table {{overflow-x: auto}}
table {{border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums}}
th,td {{padding: .6rem; border-bottom: 1px solid #d5dce7; text-align: right; white-space: nowrap}}
th:first-child,td:first-child {{text-align: left}} th {{background: #f0f3f8}}
pre {{overflow: auto; padding: 1rem; background: #f0f3f8}} li {{color: #812b0d}}
</style>
<main><h1>Almond benchmark report</h1>
<p>Wall-clock latency per operation. Change is positive when the current build takes longer.</p>
<ul>{incompatibilities}</ul>
<div class="table"><table><thead><tr>{columns}</tr></thead><tbody>{"".join(table)}</tbody></table></div>
<section>{"".join(figures)}</section>
<details><summary>Measurement and binary metadata</summary>
<pre>{html.escape(json.dumps(context, indent=2, ensure_ascii=False))}</pre></details>
</main></html>
""")
