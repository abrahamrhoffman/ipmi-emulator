"""Read-only, offline views of a persisted rollout snapshot."""

from datetime import datetime, timezone
from html import escape
import math

NODES = ("spark0", "spark1")
MODES = {"demo": "Simulation · no hosts contacted", "docker": "Docker test · local containers",
         "live": "LAN deployment · two Spark targets", "unknown": "Unverified environment"}
STATES = {"pending": "Pending", "rolling": "Rolling out", "paused": "Paused",
          "promoted": "Promoted", "reverting": "Reverting", "rolled_back": "Rolled back",
          "recovery_required": "Recovery required", "unknown": "Unknown state"}


def _esc(value):
    return "—" if value is None else escape(str(value))


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _count(value):
    return f"{value:,}" if _number(value) else "—"


def _pct(value):
    return f"{value:g}%" if _number(value) and value <= 100 else "—"


def _clock(iso, short=False):
    if not iso:
        return "—"
    try:
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if t.tzinfo:
            t = t.astimezone(timezone.utc)
            return t.strftime("%H:%M:%S.%f")[:-3] if short else t.strftime("%d %b %Y · %H:%M:%S UTC")
    except ValueError:
        pass
    return _esc(iso)


def _identity(s):
    mode, state = s.get("mode"), s.get("state")
    return mode if mode in MODES else "unknown", state if state in STATES else "unknown"


def _probes(s):
    for event in s.get("events", []):
        if event.get("kind") == "probe" and event.get("node") in NODES:
            yield event, event.get("data") or {}


def _settings(cfg):
    flag = cfg.get("prefix_cache")
    cache = "on" if flag is True else "off" if flag is False else "—"
    text = f'Prefix cache {cache} · Batch limit {_count(cfg.get("max_batch"))}'
    if cfg.get("fault_pct"):
        text += f' · Injected faults {_pct(cfg["fault_pct"])}'
    return text


def _node(name, node):
    cfg = node.get("config")
    if not isinstance(cfg, dict):
        cfg = {}
    p = _pct(cfg.get("percent"))
    if p == "—":
        detail = '<p>Waiting for a confirmed configuration.</p>'
    else:
        detail = (f'<div class="track" aria-hidden="true"><div style="width:{p}"></div></div>'
                  f'<p>{_settings(cfg)}</p>')
    rev = _esc(str(node.get("revision") or "—")[:12])
    return f"""<article><div class="line"><h3>{name}</h3><b>{p} candidate</b></div>
    {detail}<small>Revision <code>{rev}</code> · Sequence {_count(node.get("sequence"))}</small></article>"""


def _plan(stages, step, state):
    items = []
    for i, target in enumerate(stages):
        if i < step:
            status, cls = "Cleared", "ok"
        elif i == step and state in ("rolling", "pending", "paused"):
            status, cls = "Next gate", "mark"
        else:
            status, cls = "Uncleared", ""
        items.append(f"""<li class="{cls}"><small>{i+1:02} · {status}</small>
        <strong>{_pct(target.get("percent"))}</strong>{_esc(target.get("node"))}</li>""")
    return '<ol class="plan">' + "".join(items) + "</ol>" if items else "<p>No stages recorded.</p>"


def _probe_summary(data, policy):
    """Describe a single window. The controller alone decides whether to advance."""
    if (not all(_number(data.get(k)) for k in
                ("requests", "errors", "mismatches", "exposed", "p95_ms", "percent"))
            or not all(_number(policy.get(k)) for k in ("max_errors", "max_p95_ms"))):
        return "Incomplete"
    issues = []
    if data["requests"] != 100 or data["exposed"] != data["percent"]:
        issues.append("Coverage")
    if data["errors"] > policy["max_errors"]:
        issues.append("Errors")
    if data["mismatches"]:
        issues.append("Routing")
    if data["p95_ms"] > policy["max_p95_ms"]:
        issues.append("Latency")
    return " + ".join(issues) or "Within limits"


def _health(probes, policy):
    if not probes:
        return "<p>No probe windows recorded.</p>"
    rows = []
    for event, d in probes:
        label = _probe_summary(d, policy)
        cls = "" if label == "Within limits" else "alert"
        ms = f'{d["p95_ms"]:.3f}' if _number(d.get("p95_ms")) else "—"
        rows.append(f"""<tr class="{cls}"><td>{_clock(event.get("at"), True)}</td>
        <td>{event["node"]}</td><td>{_pct(d.get("percent"))}</td>
        <td>{_count(d.get("exposed"))} / {_count(d.get("requests"))}</td>
        <td>{_count(d.get("errors"))}</td><td>{_count(d.get("mismatches"))}</td>
        <td>{ms}</td><td>{label}</td></tr>""")
    headers = ("UTC", "Host", "Target", "Exposed / sent", "Errors", "Mismatches", "p95 (ms)", "Checks")
    head = "".join(f'<th scope="col">{h}</th>' for h in headers)
    return f"""<div class="scroll" role="region" tabindex="0" aria-label="Probe windows">
    <table aria-label="Synthetic requests by window"><thead><tr>{head}</tr></thead>
    <tbody>{''.join(rows)}</tbody></table></div>"""


def _audit(events):
    rows = []
    for e in events:
        kind = _esc(e.get("kind"))
        rows.append(f"""<li><time>{_clock(e.get("at"), True)}</time><b>{kind}</b>
        <code>{_esc(e.get("node") or "—")}</code><span>{_esc(e.get("message"))}</span></li>""")
    return f"""<details><summary>Event log · {len(rows)} entries</summary>
    <p>In recording order, with times in UTC.</p><ol class="log">{''.join(rows)}</ol></details>"""


def _total(probes, key):
    values = [data.get(key) for _, data in probes]
    return sum(values) if values and all(map(_number, values)) else None


def _headline(probes):
    stats = (("Probe windows", len(probes)), ("Requests", _total(probes, "requests")),
             ("Errors", _total(probes, "errors")), ("Routing mismatches", _total(probes, "mismatches")))
    return "".join(f"<div><strong>{_count(value)}</strong><small>{k}</small></div>" for k, value in stats)


def render(s: dict) -> str:
    mode, state = _identity(s)
    status = STATES[state]
    step, stages = s.get("step", 0), s.get("stages", [])
    cfg, policy = s.get("candidate") or {}, s.get("policy") or {}
    probes = list(_probes(s))
    hosts = "".join(_node(k, s.get("nodes", {}).get(k) or {}) for k in NODES)
    reason = _esc(s.get("reason") or "No decision detail recorded.")
    tone = "ok" if state == "promoted" else ("mark" if state in ("pending", "rolling") else "warn")
    ids = [("Run", s.get("run_id")), ("Manifest SHA-256", s.get("manifest_sha")),
           ("Service SHA-256", s.get("service_sha")), ("Signer", s.get("signer"))]
    for name in NODES:
        node = s.get("nodes", {}).get(name) or {}
        ids.append((f"{name} revision", node.get("revision")))
    identity = "".join(f"<dt>{k}</dt><dd><code>{_esc(v)}</code></dd>" for k, v in ids)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SparkDeploy · {MODES[mode]} · {status}</title><style>{_CSS}</style></head>
<body><header><div class="wrap"><div class="line top"><div class="brand">
<svg width="28" height="24" viewBox="0 0 28 24" aria-hidden="true">
<path d="M1 12h8l8-8h9M9 12l8 8h9" fill="none" stroke="currentColor" stroke-width="3"/>
<circle cx="24" cy="4" r="4"/><circle cx="24" cy="20" r="4"/></svg>SparkDeploy</div>
<b class="mode">{MODES[mode]}</b></div>
<div class="line hero"><div><small>Deployment status</small><h1 class="{tone}">{status}</h1></div>
<div class="stamp"><code>{_esc(s.get("run_id"))}</code><br>Updated {_clock(s.get('updated_at'))}</div></div>
<p class="reason">{reason}</p><div class="stats">{_headline(probes)}</div>
<p class="note">All counts include synthetic traffic across the entire run. No customer traffic is measured.</p>
</div></header><main class="wrap">
<section><div class="line"><h2>Rollout plan</h2><b>{step:d} / {len(stages)} gates cleared</b></div>
<p>Candidate · {_settings(cfg)}</p>{_plan(stages, step, state)}
<p>Cleared gates show progress before any rollback. Each percentage applies to one host.</p></section>
<section><h2>Last observed routing</h2><div class="hosts">{hosts}</div>
<p>These snapshots reflect the last observation of each host. Unreachable hosts may have changed.</p></section>
<section><h2>Health windows</h2>
<p>Required windows per gate · {_count(policy.get("windows"))} &nbsp; Maximum errors · {_count(policy.get("max_errors"))}
&nbsp; Maximum p95 · {_count(policy.get("max_p95_ms"))} ms &nbsp; Allowed mismatches · 0</p>
{_health(probes, policy)}</section>
<section>{_audit(s.get("events", []))}</section>
<section><h2>Release identity</h2><p>Started {_clock(s.get("created_at"))}</p>
<dl>{identity}</dl></section>
<footer>SparkDeploy · Offline snapshot · {MODES[mode]}</footer></main></body></html>"""


def prometheus(s: dict) -> str:
    """Bounded labels suitable for an overwritten textfile per environment."""
    mode, state = _identity(s)
    lines = []

    def gauge(name, help_text, values):
        name = "sparkdeploy_" + name
        lines.extend([f"# HELP {name} {help_text}", f"# TYPE {name} gauge"])
        for labels, value in values:
            if _number(value):
                lines.append(f'{name}{{mode="{mode}"{labels}}} {value:.12g}')

    gauge("state", "Current recorded rollout state.", [(f',state="{state}"', 1)])
    gauge("completed_stages", "Stages cleared before any rollback.", [("", s.get("step"))])
    gauge("planned_stages", "Stages in the rollout plan.", [("", len(s.get("stages", [])))])
    labels = {h: f',node="{h}"' for h in NODES}
    cohorts = []
    for host in NODES:
        node = s.get("nodes", {}).get(host) or {}
        cfg = node.get("config")
        p = cfg.get("percent") if isinstance(cfg, dict) else None
        if _number(p) and p <= 100:
            cohorts.append((labels[host], p / 100))
    gauge("cohort_ratio", "Last observed candidate share on each host.", cohorts)
    probes = list(_probes(s))
    last = {e["node"]: d for e, d in probes}
    for key, label in (("requests", "Requests"), ("errors", "Errors"),
                       ("exposed", "Requests routed to the candidate"), ("mismatches", "Routing mismatches")):
        gauge("run_" + key, f"{label} across all synthetic probes in the run.",
              [("", _total(probes, key))])
        gauge("probe_" + key, f"{label} in the most recent synthetic probe on each host.",
              [(labels[h], d.get(key)) for h, d in last.items()])
    gauge("probe_p95_seconds", "95th percentile latency in the most recent synthetic probe.",
          [(labels[h], d["p95_ms"] / 1000) for h, d in last.items() if _number(d.get("p95_ms"))])
    return "\n".join(lines) + "\n"


_CSS = """
*{box-sizing:border-box}
body{margin:0;color:#173046;background:#eff3f6;font:14px/1.5 system-ui,sans-serif;
     font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.wrap{width:min(1180px,94%);margin:auto}
.line,.brand{display:flex;gap:10px;align-items:center;justify-content:space-between;flex-wrap:wrap}
header{background:#10263b;color:white;padding:24px 0}
.brand{font-size:20px;font-weight:720;letter-spacing:-.5px}
svg{color:#54dbc1;fill:currentColor}
.mode{background:#243f55;color:#f4f9fc;border-radius:6px;padding:6px 10px;font-size:13px}
.hero{margin-top:29px;align-items:flex-end}
small,.stamp,.note{font-size:13px;color:#bdd0df}
code,time{font:13px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace}
.stamp{text-align:right}
.stamp code{color:white}
h1,h2,h3,p,ol,dd{margin:0}
h1{font-size:clamp(34px,5vw,52px);letter-spacing:-.04em;line-height:1.1}
h1.ok{color:#75ebcb}
h1.mark{color:#a6d6ff}
h1.warn{color:#ffd293}
.reason{margin:12px 0 22px;font-size:16px;max-width:88ch}
.stats,.hosts,.plan{display:grid;gap:12px}
.stats{grid-template-columns:repeat(4,1fr);border-top:1px solid #40596d;padding-top:14px}
strong{display:block;font-size:25px;line-height:1.4;letter-spacing:-.03em}
.note{margin-top:12px}
section{margin-top:16px;background:#fff;border-radius:12px;border:1px solid #dce4e9;padding:22px}
h2,summary{font-size:19px;font-weight:690;letter-spacing:-.4px}
h3{font:600 16px ui-monospace,SFMono-Regular,monospace}
section p{margin-top:7px;color:#496175}
.plan{grid-template-columns:repeat(6,1fr);gap:8px}
ol{list-style:none;padding:0}
ol,.hosts,.scroll{margin-top:14px}
.plan li,article{background:#f3f6f8;border-radius:7px;padding:14px}
.plan li{border-top:4px solid #d9e2e8}
.plan .ok{color:#04594e;background:#e8f7f0;border-color:#148275}
.plan .mark{color:#225b94;background:#eaf3ff;border-color:#4486c0}
.plan small{color:inherit;font-weight:550}
.hosts{grid-template-columns:repeat(2,1fr)}
article{padding:16px}
article small{display:block;color:#496175;margin-top:8px}
.track{margin-top:12px;background:#d8e3eb;height:8px;border-radius:4px;overflow:hidden}
.track div{height:100%;background:#138475}
.scroll{overflow:auto;max-height:430px}
table{border-collapse:collapse;width:100%;text-align:right;white-space:nowrap}
th,td{padding:10px 12px;border-bottom:1px solid #e1e8ed}
th{background:#f3f6f8;color:#395367;font-size:13px;position:sticky;top:0}
td:nth-child(-n+2),th:nth-child(-n+2),td:last-child,th:last-child{text-align:left}
.alert{color:#8e351d;background:#fff0e8}
.alert td:last-child{font-weight:bold}
summary{cursor:pointer}
.log li{display:grid;grid-template-columns:115px 140px 70px 1fr;gap:10px;padding:10px 0;
        border-top:1px solid #edf2f5}
dl{display:grid;grid-template-columns:170px 1fr;gap:8px 12px;margin-bottom:0}
dt{font-weight:650}
footer{color:#496175;padding:18px 0 30px}
@media(max-width:840px){
.plan{grid-template-columns:repeat(3,1fr)}
.stamp{text-align:left}
.log li{grid-template-columns:105px 1fr 65px}
.log span{grid-column:1/-1}
}
@media(max-width:680px){
section{padding:15px}
.hosts,dl{grid-template-columns:1fr}
dl{gap:3px}
dt{margin-top:8px}
.stats,.plan{grid-template-columns:repeat(2,1fr)}
.plan li{padding:10px}
}
@media print{
header,.mode{background:white;color:#173046}
header *,header h1.warn,header h1.ok,header h1.mark,.stamp code{color:#173046}
.scroll{overflow:visible;max-height:none}
th,td{font-size:10px;padding:4px}
article,tr,li{break-inside:avoid}
}
"""
