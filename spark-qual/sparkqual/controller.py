"""Paired trials, physical host checks and replayable evidence."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
import copy
import json
import os
import re
import subprocess
import tempfile
import time
import uuid

from . import PORTABLE, REVISION, gate, report
from .config import VARIANTS, digest, dump, version
from .demo import simulate
from .hosts import HOSTS, Host, lab_check, targets


def write(path, content):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as f:
        f.write(content)
    os.replace(f.name, path)


def run_path(base, run_id):
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8}", run_id):
        raise ValueError("invalid run ID")
    return base / run_id


def read_report(base, run_id):
    obj = json.loads((run_path(base, run_id) / "run.json").read_text())
    if not isinstance(obj, dict):
        raise ValueError("invalid saved evidence")
    checksum = obj.pop("checksum", None)
    if digest(obj) != checksum or obj["run_id"] != run_id:
        raise ValueError("the saved evidence has changed")
    return obj


def store(base, result):
    dest = run_path(base, result["run_id"])
    history = []
    for prev in sorted(base.glob("*/run.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True):
        try:
            item = read_report(base, prev.parent.name)
            if item["mode"] == result["mode"]:
                history.append(item)
        except (OSError, KeyError, TypeError, ValueError):
            continue
        if len(history) == 7:
            break
    history.reverse()
    metrics = report.prometheus(result)
    html = report.render(result, history)
    write(dest / "run.json", json.dumps(dict(result, checksum=digest(result)), indent=2))
    write(dest / "metrics.prom", metrics)
    write(dest / "report.html", html)
    write(base / (result["mode"] + ".prom"), metrics)
    write(base / (result["mode"] + ".html"), html)
    return dest


def order(round_index, phase):
    # Concurrent counterbalancing. Within a host, alternate AB and BA.
    return {h: VARIANTS[(round_index + phase + j) % 2] for j, h in enumerate(HOSTS)}


def parallel(nodes, fn):
    pool = ThreadPoolExecutor(max_workers=2)
    pending = {pool.submit(fn, h, node): h for h, node in nodes.items()}
    results, errors = {}, []
    try:
        for f in as_completed(pending):
            h = pending[f]
            try:
                results[h] = f.result()
            except Exception as exc:
                errors.append(f"{h}: {exc}")
    except BaseException:
        for node in nodes.values():
            node.close(abort=True)
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    if errors:
        raise RuntimeError(" | ".join(errors))
    return {h: results[h] for h in HOSTS}


def preflight(nodes, lab, verify):
    checks = lab_check(lab, verify)
    info = parallel(nodes, lambda h, node: node.open())
    if info["spark0"]["device_id"] == info["spark1"]["device_id"]:
        raise ValueError("the two destinations resolve to the same GPU")
    for h, item in info.items():
        print(f"{h}  {item['gpu']}  driver {item['driver']}  "
              f"{item['ram_free_gib']} GiB RAM free", flush=True)
    return info, checks


def material(info):
    return {k: info[k] for k in ("device_id", "driver", "gpu", "kernel", "docker")}


def frozen(state):
    """Only identity and software must match; compare different hosts within themselves."""
    return {h: {"ids": {tag: rec["id"] for tag, rec in node["images"].items()},
                "files": node["files"]} for h, node in state.items()}


def assert_stable(state, previous):
    locked = frozen(state)
    if locked["spark0"] != locked["spark1"]:
        raise RuntimeError("image or model mismatch between Sparks")
    if previous and previous.get("artifacts") and locked != frozen(previous["artifacts"]):
        raise RuntimeError("replay refused: image ID or model content changed")


def verify_row(row, config, expected_image=None):
    w = config["workload"]
    if not isinstance(row, dict) or len(row["samples"]) != w["requests"]:
        raise ValueError("incomplete sample set")
    if (len(row["checks"]) != len(w["checks"]) or
            any(c["expected"] != spec["expected"].strip() or
                c["passed"] is not (c["actual"] == c["expected"] and c["finish_reason"] == "stop")
                for c, spec in zip(row["checks"], w["checks"])) or
            row["correct"] is not all(c["passed"] for c in row["checks"])):
        raise ValueError("invalid correctness evidence")
    if expected_image and (row.get("simulated") or row["gpu_seconds"] <= 0 or
                           row.get("image_id") != expected_image):
        raise ValueError("hardware or image evidence mismatch")
    dump(row)  # reject non-finite results


def doctor(lab, verify=False):
    nodes = {h: Host(v, doctor=True) for h, v in targets(lab).items()}
    try:
        info, checks = preflight(nodes, lab, verify)
        print("Lab commands:", ", ".join(checks))
        print("Both physical Sparks available. No images pulled or workloads launched.")
        return info
    finally:
        for node in nodes.values():
            node.close()


def revision():
    # Record source identity without capturing origin URLs, local paths or tokens.
    if PORTABLE:
        return REVISION
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], stderr=subprocess.DEVNULL,
                                       timeout=5, text=True, cwd=Path(__file__).parent).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def run(config, base, lab, *, live=False, scenario="healthy", verify=False,
        smoke=False, previous=None, factory=Host):
    start = time.monotonic()
    when = datetime.now(timezone.utc)
    ident = when.strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
    spec = copy.deepcopy(config)
    rounds = 1 if smoke else spec["rounds"]
    if smoke:
        spec["rounds"] = 1
    result = dict(schema=1, source_commit=revision(), run_id=ident, mode="live" if live else "demo",
                  started_at=when.isoformat(), tool_sha256=version(), smoke=smoke,
                  config=spec, config_sha256=digest(spec), hosts={}, artifacts={},
                  rows=[], feedback_s=None, gpu_hours=0.0, lab_checks=[], elapsed_s=0.0,
                  scenario=None if live else scenario,
                  replay_of=previous["run_id"] if previous else None)
    dest = run_path(base, ident)
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    write(dest / "profile.json", json.dumps(spec, indent=2))
    print(f"{ident}  {result['mode'].upper()}  {rounds} paired round(s) per host", flush=True)
    nodes = {}
    aborted = False
    try:
        if live:
            nodes = {h: factory(v) for h, v in targets(lab).items()}
            info, checks = preflight(nodes, lab, verify)
            result.update(hosts=info, lab_checks=checks)
            if previous and previous["hosts"]:
                for h in HOSTS:
                    if material(info[h]) != material(previous["hosts"][h]):
                        raise RuntimeError(f"replay refused: {h} hardware or system software changed")
            print("Resolving ARM64 images and checking pinned model files on both hosts. "
                  "Initial downloads can take several minutes.", flush=True)
            result["artifacts"] = parallel(nodes, lambda h, node: node.prepare(spec))
            assert_stable(result["artifacts"], previous)
        else:
            result["hosts"] = {h: {"gpu": "Simulated", "driver": "fixture"} for h in HOSTS}
        write(dest / "environment.json", json.dumps({k: result[k] for k in
              ("source_commit", "tool_sha256", "config_sha256", "hosts", "artifacts")}, indent=2))
        for i in range(rounds):
            for phase in range(2):
                variants = order(i, phase)
                if live:
                    # A pull or a previous server launch can take many minutes.
                    lab_check(lab)
                    print(f"Round {i + 1}/{rounds} • " +
                          "  ".join(f"{h} {v}" for h, v in variants.items()), flush=True)
                    rows = parallel(nodes, lambda h, node: node.trial(variants[h]))
                else:
                    rows = {h: simulate(h, i, v, spec, scenario) for h, v in variants.items()}
                for h, row in rows.items():
                    var = variants[h]
                    expected = result["artifacts"][h]["images"][spec[var]["image"]]["id"] if live else None
                    verify_row(row, spec, expected)
                    row.update(host=h, round=i, variant=var, phase=phase)
                    result["rows"].append(row)
                    result["gpu_hours"] += row["gpu_seconds"] / 3600
                    with (dest / "trials.jsonl").open("a", encoding="utf-8") as out:
                        print(dump(row), file=out, flush=True)
                    if live:
                        print(f"  {h}: {row['tokens_s']:.2f} tokens/s, "
                              f"TTFT {row['ttft_ms']:.1f} ms, correct={row['correct']}", flush=True)
            if i == 0:
                result["feedback_s"] = time.monotonic() - start
        if live:
            lab_check(lab)
        result["gate"] = gate.evaluate(result["rows"], spec["policy"], rounds)
    except (Exception, KeyboardInterrupt) as exc:
        aborted = True
        detail = "interrupted by user" if isinstance(exc, KeyboardInterrupt) else str(exc)
        result["gate"] = dict(verdict="error", reasons=[detail], metrics=[])
    finally:
        for node in nodes.values():
            node.close(abort=aborted)
    result["elapsed_s"] = time.monotonic() - start
    store(base, result)
    return result


def record_decision(base, action, ident=None):
    """Pin a successful candidate locally. This is not a production deployment."""
    import fcntl
    base.mkdir(parents=True, exist_ok=True)
    register = base / "approved.json"
    with (base / "approval.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(register.read_text()) if register.exists() else {"stack": [], "log": []}
        if action == "rollback":
            if len(state["stack"]) < 2:
                raise ValueError("no prior local approval to restore")
            ident = state["stack"][-2]
        elif action != "promote" or not ident or ident in state["stack"]:
            raise ValueError("expected a fresh run ID")
        record = read_report(base, ident)
        cfg = record["config"]
        if (record["mode"] != "live" or record["smoke"] or record["gate"]["verdict"] != "pass"
                or digest(cfg) != record["config_sha256"] or
                gate.evaluate(record["rows"], cfg["policy"], cfg["rounds"])["verdict"] != "pass"):
            raise ValueError("only a passing full, live qualification can be approved")
        assert_stable(record["artifacts"], None)
        images = record["artifacts"]["spark0"]["images"]
        for row in record["rows"]:
            verify_row(row, cfg, images[cfg[row["variant"]]["image"]]["id"])
        if action == "promote":
            state["stack"].append(ident)
        else:
            state["stack"].pop()
        state["current"] = dict(run_id=ident, candidate=cfg["candidate"], model=cfg["model"],
                                image_id=images[cfg["candidate"]["image"]]["id"])
        state["log"].append(dict(action=action, run_id=ident, at=datetime.now(timezone.utc).isoformat()))
        write(register, json.dumps(state, indent=2))
        return state["current"]
