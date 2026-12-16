"""Offline qualification evidence and scrapeable gauges. Neither re-runs the gate."""

from collections import Counter
from html import escape
import math
import shlex

from . import PORTABLE

_HOSTS = ("spark0", "spark1")
_VARIANTS = ("baseline", "candidate")
_VERDICTS = ("pass", "fail", "inconclusive", "error")
_NAMES = {"ttft_ms": "First token", "tpot_ms": "Time per token", "tokens_s": "Throughput"}


def _html(value):
    return "—" if value is None else escape(str(value))


def _num(n):
    return type(n) in (int, float) and math.isfinite(n)


def _fmt(n, suffix="", precision=2):
    return f"{n:,.{precision}f}{suffix}" if _num(n) else "—"


def _time(n):
    if not _num(n):
        return "—"
    if n < .01:
        return _fmt(1000 * n, " ms", 1)
    if n < 60:
        return _fmt(n, " s", 2 if n < 1 else 1)
    minutes, seconds = divmod(round(n), 60)
    return f"{minutes}m {seconds:02d}s"


def _verdict(data):
    value = data.get("gate", {}).get("verdict")
    return value if value in _VERDICTS else "error"


def _complete(rows, host):
    counts = Counter((r["round"], r["variant"]) for r in rows if r["host"] == host)
    return sum(all(counts[i, v] == 1 for v in _VARIANTS) for i in {k[0] for k in counts})


def _checks(rows, host, variant):
    checks = [c for r in rows if r["host"] == host and r["variant"] == variant
              for c in r.get("checks", [])]
    return sum(c.get("passed") is True for c in checks), len(checks)


def _table(title, headers, body):
    return (f'<div class="scroll" role="region" tabindex="0" aria-label="{_html(title)}">'
            f'<table aria-label="{_html(title)}"><thead><tr>'
            + "".join(f'<th scope="col">{_html(k)}</th>' for k in headers)
            + "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>")


def _band(m, domain):
    """Draw a confidence interval on a shared percentage axis, plus its own limit."""
    low, high, point, limit = (m.get(k) for k in ("lower_pct", "upper_pct", "estimate_pct", "limit_pct"))
    if not all(_num(x) for x in (low, high, point, limit)):
        return '<td colspan="5">Insufficient measurements</td>'
    tone, meaning = (("green", "Within") if high <= limit else
                     ("red", "Over") if low > limit else ("amber", "Overlaps"))
    origin, left, right, center, edge = (
        146 + 138 * x / domain for x in (0, low, high, point, limit))
    return f"""<td class="{tone}"><b>{point:+.2f}%</b></td>
    <td><svg class="band" viewBox="0 0 292 24" aria-hidden="true">
    <rect x="0" y="3" width="292" height="18" rx="3" fill="#edf2f4"/>
    <rect x="{edge:.2f}" y="3" width="{292-edge:.2f}" height="18" fill="#fbeae3"/>
    <path d="M{origin:.2f} 1v22" stroke="#748997"/>
    <path d="M{edge:.2f} 1v22" stroke="#af5026" stroke-dasharray="3 2"/>
    <g class="{tone}"><path d="M{left:.2f} 12H{right:.2f}" stroke="currentColor" stroke-width="3"/>
    <path d="M{left:.2f} 6v12 M{right:.2f} 6v12" stroke="currentColor" stroke-width="2"/>
    <circle cx="{center:.2f}" cy="12" r="5" fill="currentColor" stroke="white" stroke-width="1.5"/></g>
    </svg></td><td>{low:+.2f}% to {high:+.2f}%</td><td>{limit:g}%</td>
    <td class="{tone}"><b>{meaning}</b></td>"""


def _metrics(data):
    metrics = data.get("gate", {}).get("metrics", [])
    if not metrics:
        return '<p class="empty">No confidence intervals are available for this run.</p>'
    domain = max([1.0] + [abs(m[k]) for m in metrics
                          for k in ("upper_pct", "lower_pct", "estimate_pct", "limit_pct")
                          if _num(m.get(k))])
    body = []
    for m in metrics:
        metric = _html(_NAMES.get(m["metric"], m["metric"]))
        body.append(f'<tr><th scope="row">{metric}</th><td>{_html(m["host"])}</td>'
                    + _band(m, domain) + '</tr>')
    confidence = data.get("config", {}).get("policy", {}).get("confidence")
    label = f'{100*confidence:g}% interval' if _num(confidence) else 'Interval'
    return _table("Candidate regressions", [
        "Metric", "Host", "Regression", "Faster  ←  0  →  Slower", label, "Limit", "Band"
    ], body) + """<p class="foot">Dots show paired estimates. Bars show uncertainty and dashed
    lines mark limits. A band within the limit still requires enough pairs and correct results.</p>"""


def _correctness(rows):
    body = []
    for host in _HOSTS:
        cells = []
        for variant in _VARIANTS:
            passed, total = _checks(rows, host, variant)
            if total:
                tone = "green" if passed == total else "red"
                cells.append(f'<td class="{tone}">{passed} / {total}</td>')
            else:
                cells.append('<td>—</td>')
        body.append(f'<tr><th scope="row">{host}</th>' + "".join(cells) + '</tr>')
    return _table("Exact checks passed", ["Host", "Baseline", "Candidate"], body)


def _pairs(rows):
    if not rows:
        return '<p class="empty">No benchmark samples were recorded.</p>'
    result = []
    telemetry = any("startup_s" in r for r in rows)
    for i in sorted({r["round"] for r in rows}):
        batch = [r for r in rows if r["round"] == i]
        complete = all(_complete(batch, h) == 1 for h in _HOSTS)
        mismatches = []
        body = []
        for row in sorted(batch, key=lambda r: (r["host"], r["variant"])):
            name = f'{_html(row["host"])} / {_html(row["variant"])}'
            check = "Correct" if row.get("correct") is True else "Check failed"
            values = [_fmt(row.get(k)) for k in (
                "ttft_ms", "ttft_p99_ms", "tpot_ms", "tpot_p99_ms", "tokens_s", "gpu_seconds")]
            if telemetry:
                values.extend([_fmt(row.get("startup_s"), " s"), " → ".join(
                    _fmt(row.get(k, {}).get("temperature_c"), " °C", 1) for k in ("before", "after")
                )])
            body.append(f'<tr><th scope="row">{name}</th><td>' + '</td><td>'.join(values) +
                        f'</td><td>{check}</td></tr>')
            for c in row.get("checks", []):
                if c.get("passed") is True:
                    continue
                mismatches.append(
                    f'<li>{name} · Expected <code>{_html(c.get("expected"))}</code>, received '
                    f'<code>{_html(c.get("actual"))}</code> · finish {_html(c.get("finish_reason"))}</li>')
        state = "Both hosts" if complete else "Incomplete pair"
        if mismatches:
            state += f" · {len(mismatches)} failed check" + ("s" if len(mismatches) > 1 else "")
        table = _table(f"Round {i}", ["Host / build", "TTFT", "p99 TTFT", "TPOT", "p99 TPOT",
                                         "Tokens/s", "GPU s", *(["Startup", "GPU before → after"] if telemetry else []), "Answers"], body)
        result.append(f'<details><summary>Round {i} <span>{state}</span></summary>{table}')
        if mismatches:
            result.append('<ul class="red">' + ''.join(mismatches) + '</ul>')
        result.append('</details>')
    return "".join(result)


def _history(data, history):
    past = [r for r in history if r.get("mode") == data.get("mode")
            and r.get("run_id") != data.get("run_id")][-7:]
    if not past:
        return '<p class="empty">This is the first run in this mode.</p>'
    runs = past + [data]
    scale = max([0.001] + [r['feedback_s'] for r in runs if _num(r.get("feedback_s"))])
    body = []
    for run in runs:
        value = run.get("feedback_s")
        bar = (f'<meter min="0" max="{scale}" value="{value}" aria-hidden="true"></meter>'
               if _num(value) else "")
        verdict = _verdict(run)
        body.append(f"""<tr><th scope="row">{_html(run.get("run_id"))}</th>
        <td class="{verdict}">{verdict.upper()}</td><td>{bar}{_time(value)}</td>
        <td>{_time(run.get("elapsed_s"))}</td><td>{_fmt(run.get("gpu_hours"), "", 4)}</td></tr>""")
    return _table("Previous runs and current run", [
        "Run · oldest first", "Verdict", "First pair", "Elapsed", "GPU hours"
    ], body) + '<p class="foot">Up to eight runs in this mode. Workloads and builds may differ.</p>'


def _replay(data):
    cfg = data.get("config", {})
    model, work = cfg.get("model", {}), cfg.get("workload", {})
    items = [("Model", model.get("repo")), ("Revision", model.get("revision"))]
    for variant in _VARIANTS:
        build = cfg.get(variant, {})
        items.append((variant.title() + " image", build.get("image")))
        if "prefix_cache" in build:
            items.append((variant.title() + " cache", "Enabled" if build["prefix_cache"] else "Disabled"))
        ids = sorted({r["image_id"] for r in data.get("rows", [])
                      if r["variant"] == variant and r.get("image_id")})
        if ids:
            items.append((variant.title() + " image ID", ", ".join(ids)))
        packages = next((r.get("packages") for r in data.get("rows", [])
                         if r["variant"] == variant and r.get("packages")), None)
        if packages:
            items.append((variant.title() + " packages", ", ".join(
                f"{key} {v}" for key, v in sorted(packages.items()))))
        if build.get("revision"):
            items.append((variant.title() + " source", build["revision"]))
    for host in _HOSTS:
        device = data.get("hosts", {}).get(host, {})
        if device:
            items.append((host, ' · '.join(str(x) for x in (
                device.get('gpu'), 'Driver ' + str(device['driver']) if device.get('driver') else None
            ) if x)))
    if work:
        items.extend([("Requests per run", work.get("requests")), ("Concurrency", work.get("concurrency")),
                      ("Output limit", work.get("max_tokens"))])
    executable = 'python3 "$HOME/Downloads/SparkQual.pyz"' if PORTABLE else './labctl qualify'
    command = executable + ' replay ' + shlex.quote(str(data["run_id"]))
    if data.get('mode') == 'live':
        command += ' --live'
    return "<dl>" + "".join(f'<dt>{k}</dt><dd>{_html(v)}</dd>' for k, v in items if v is not None) + (
        "</dl><p>Replay from the lab repository root. Include any custom results directory "
        f"or lab root used for this run.</p><pre><code>{_html(command)}</code></pre>")


def render(report: dict, history: list[dict]) -> str:
    """Render a standalone report suitable for offline viewing. No JavaScript."""
    rows = report.get("rows", [])
    cfg, gate = report.get("config", {}), report.get("gate", {})
    verdict = _verdict(report)
    mode = ('<strong class="demo">Simulated · no hardware verdict</strong>'
            if report.get("mode") != "live" else '<strong class="live">Hardware run</strong>')
    reasons = "".join(f'<li>{_html(reason)}</li>' for reason in gate.get("reasons", []))
    if report.get("error") and report["error"] not in gate.get("reasons", []):
        reasons += f'<li>{_html(report["error"])}</li>'
    notices = f'<ul class="notice">{reasons}</ul>' if reasons else ""
    completed = sum(_complete(rows, h) for h in _HOSTS)
    total = 2 * cfg['rounds'] if _num(cfg.get('rounds')) else "—"
    run = _html(report["run_id"])
    model = _html(cfg.get("model", {}).get("repo"))
    subtitle = ""
    if all("prefix_cache" in cfg.get(v, {}) for v in _VARIANTS):
        a, b = ("on" if cfg[v]["prefix_cache"] else "off" for v in _VARIANTS)
        subtitle = f'<div class="cache">Prefix caching · baseline {a} → candidate {b}</div>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SparkQual · {_html(report.get("mode"))} · {verdict} · {run}</title>
<style>{_CSS}</style></head><body>
<header><div class="wrap"><div class="line"><div class="brand">
<svg viewBox="0 0 36 28" width="36" height="28" aria-hidden="true">
<path d="M0 24L13 4H22L9 24Z" fill="#46dac5"/><path d="M14 24L27 4H36L23 24Z" fill="#acf6ed"/>
</svg>SparkQual</div>{mode}</div>
<div class="line hero"><div><div class="kicker">Inference qualification</div>
<h1><em class="{verdict}">{verdict.upper()}</em> {model}</h1>{subtitle}</div>
<div class="meta"><code>{run}</code><br>{_html(report.get('started_at'))}</div></div>
<div class="stats"><div>First paired result<b>{_time(report.get('feedback_s'))}</b></div>
<div>Total duration<b>{_time(report.get('elapsed_s'))}</b></div>
<div>GPU hours<b>{_fmt(report.get('gpu_hours'), '', 4)}</b></div>
<div>Host pairs<b>{completed} / {total}</b></div></div></div></header>
<main class="wrap">{notices}
<section class="intervals"><h2>Candidate vs. baseline</h2>
<p>Positive values mean higher latency or lower throughput. Each comparison pairs builds on the same host.</p>
{_metrics(report)}</section>
<div class="split"><section><h2>Correctness</h2>
<p>Exact answers passed out of all checks performed.</p>{_correctness(rows)}</section>
<section><h2>Run history</h2>{_history(report, history)}</section></div>
<section><h2>Paired measurements</h2>
<p>Expand a round to compare both builds. Numbering starts at zero. TTFT measures time to the first token.
TPOT measures time per subsequent output token. Latencies are in milliseconds and show the median unless marked p99.</p>
{_pairs(rows)}</section><section><h2>Environment and replay</h2>
{_replay(report)}</section></main></body></html>"""


def prometheus(report: dict) -> str:
    """Emit bounded-label gauges in Prometheus text exposition format."""
    lines = []
    rows = report.get("rows", [])
    mode = "live" if report.get("mode") == "live" else "demo"

    def gauge(name, description, samples):
        name = "sparkqual_" + name
        lines.extend([f"# HELP {name} {description}", f"# TYPE {name} gauge"])
        for labels, value in samples:
            if not _num(value):
                continue
            attrs = ",".join(f'{k}="{v}"' for k, v in {"mode": mode, **labels}.items())
            lines.append(f"{name}{{{attrs}}} {value}")

    gauge("gate_verdict", "One for the current verdict, zero for others.",
          [({"verdict": v}, int(v == _verdict(report))) for v in _VERDICTS])
    gauge("elapsed_seconds", "Elapsed time of the run.", [({}, report.get("elapsed_s"))])
    gauge("feedback_seconds", "Time to first paired result.", [({}, report.get("feedback_s"))])
    if _num(report.get("gpu_hours")):
        gauge("gpu_seconds", "Aggregate GPU time.", [({}, report["gpu_hours"] * 3600)])
    gauge("completed_pairs", "Complete baseline and candidate pairs.",
          [({"host": h}, _complete(rows, h)) for h in _HOSTS])
    checks = []
    for host in _HOSTS:
        for variant in _VARIANTS:
            passed, n = _checks(rows, host, variant)
            for result, count in [("passed", passed), ("failed", n - passed)]:
                checks.append(({"host": host, "variant": variant, "result": result}, count))
    gauge("correctness_checks", "Exact answer checks in this run.", checks)
    for key, name in [("estimate", "regression"), ("upper", "upper"), ("lower", "lower"), ("limit", "limit")]:
        samples = []
        for m in report.get("gate", {}).get("metrics", []):
            value = m.get(key + "_pct")
            if m.get("host") in _HOSTS and m.get("metric") in _NAMES and _num(value):
                samples.append(({"host": m["host"], "metric": m["metric"]}, value / 100))
        gauge(name + "_ratio", f"Regression {key} as a fraction. Positive means worse.", samples)
    return "\n".join(lines) + "\n"

_CSS = """
*{box-sizing:border-box}
body{margin:0;background:#f2f6f8;color:#172d3c;font:14px/1.5 system-ui,sans-serif;
     font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.wrap{max-width:1232px;padding:0 36px;margin:auto}
header{background:#102733;color:#fff;padding:24px 0 26px}
.line,.brand{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.brand{font-size:19px;font-weight:700;letter-spacing:-.4px}
strong,.kicker,thead,em{font:700 11px/1.45 system-ui,sans-serif;text-transform:uppercase;letter-spacing:1.2px}
strong,em{padding:6px 11px;border-radius:5px}
.demo,em.inconclusive{background:#ffe3a5;color:#693c00}
.live,em.pass{background:#a7f3e0;color:#005843}
em.fail,em.error{background:#ffcec7;color:#8f1a10}
.hero{padding:29px 0 24px}
.kicker{color:#99c1d1}
.cache{margin-top:7px;color:#bdd3dc}
h1{margin:9px 0 0;display:flex;flex-wrap:wrap;align-items:center;gap:14px;font-size:clamp(21px,3vw,30px);
   line-height:1.25;letter-spacing:-.9px}
.meta{color:#afc8d4;font-size:12px;text-align:right;line-height:1.9}
.meta code{color:white;font-size:13px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:18px;color:#bdd3dc;
       font-size:13px;border-top:1px solid #38515f;padding-top:18px}
.stats b{display:block;margin-top:3px;color:white;font-size:24px;font-weight:600;letter-spacing:-.5px}
main{padding-bottom:24px!important}
section,.notice{background:white;border:1px solid #d6e1e6;border-radius:12px;padding:22px 24px;
               margin:18px 0 0;min-width:0}
.notice{border-left:4px solid #375977;padding:15px 20px 15px 36px}
.split{display:grid;grid-template-columns:2fr 3fr;gap:18px}
h2{margin:0 0 6px;letter-spacing:-.5px;font-size:19px}
p{color:#475f6c;margin:0 0 14px}
p.foot,.empty{margin:15px 0 0;font-size:13px}
.scroll{overflow:auto;margin-top:13px}
table{border-collapse:collapse;width:100%;white-space:nowrap;font-size:13px;text-align:right;overflow-wrap:normal}
thead{background:#f2f6f8;color:#536775;font-size:10px;letter-spacing:.7px}
td,th{padding:10px 11px;border-bottom:1px solid #e1e9ed;text-align:right}
th:first-child,td:first-child{text-align:left}
thead th{height:34px}
tbody tr:hover{background:#f7fafb}
.band{display:block;min-width:170px;max-width:292px;width:100%;margin-left:auto}
.intervals th:nth-child(4){text-align:center}
.pass,.green{color:#006c59}
.fail,.error,.red{color:#b22f24}
.inconclusive,.amber{color:#8e5200}
meter{width:70px;height:11px;margin-right:8px}
meter::-webkit-meter-optimum-value{background:#00836d}
details{border-top:1px solid #d8e5e9}
summary{padding:12px 0;font-weight:650;cursor:pointer}
summary:hover{color:#006c59}
summary span{margin-left:16px;font-size:13px;font-weight:400;color:#506875}
details[open]{padding-bottom:16px}
details[open] summary{padding-bottom:2px}
:focus-visible{outline:3px solid #008670;outline-offset:-3px}
dl{display:grid;grid-template-columns:160px 1fr;gap:8px}
dt{color:#526877}
dd,code{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:13px;margin:0}
pre{padding:14px 18px;color:#dcfff7;background:#102733;border-radius:6px;white-space:pre-wrap;margin-bottom:0}
@media(max-width:900px){
.wrap{padding:0 18px}.meta{text-align:left}.split{display:block}
section{padding:16px}.hero{padding:20px 0}.stats b{font-size:20px}
}
@media(max-width:760px){
.intervals table,.intervals tbody{display:block}
.intervals thead{position:absolute;clip-path:inset(100%);height:1px;overflow:hidden}
.intervals tr{display:grid;grid-template-columns:1fr auto;align-items:center;gap:3px 6px;
     border-top:1px solid #e1e9ed;padding:10px 0}
.intervals th,.intervals td{padding:0;border:0;white-space:normal}
.intervals .scroll th:first-child{background:transparent;position:static}
.intervals td:nth-child(3){text-align:left}
.intervals td:nth-child(3)::before{content:"Regression ";}
.intervals td:nth-child(4){grid-column:1/-1;grid-row:3}
.intervals td:nth-child(5){text-align:left;font-size:12px}
.intervals td:nth-child(6){font-size:12px}
.intervals td:nth-child(6)::before{content:"Limit ";}
.intervals td:nth-child(7){grid-column:2;grid-row:2}
.band{max-width:none}
}
@media(max-width:600px){
header{padding:18px 0}.wrap{padding:0 12px}.brand{font-size:16px}
.stats{grid-template-columns:1fr 1fr;gap:10px}.line{align-items:flex-start}
section{margin-top:12px;padding:14px}h1{display:grid;gap:8px}em{justify-self:start}
dl{grid-template-columns:1fr;gap:4px}dd{margin-bottom:8px}
th,td{padding:9px 8px}.scroll th:first-child{position:sticky;left:0;background:#f2f6f8}
}
@media print{
*{print-color-adjust:exact}body{background:white}.wrap{padding:0}.split{display:block}
section{break-inside:avoid;padding:12px}.scroll{overflow:visible}table{font-size:10px}
td,th{padding:6px}.band{min-width:60px}
}
"""
