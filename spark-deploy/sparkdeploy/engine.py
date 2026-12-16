"""Desired-state rollout engine. A committed journal entry precedes each write."""
from datetime import datetime, timezone
import fcntl
import json
import math
import sqlite3
import uuid
from contextlib import contextmanager

from .fleet import NODES, SERVICE, pack, sha, write

BASE = dict(prefix_cache=False, max_batch=8, fault_pct=0, percent=0)
STAGES = [dict(node=node, percent=p) for p in (10, 50, 100) for node in NODES]
POLICY = dict(max_errors=0, max_p95_ms=100, windows=2)
ACTIVE = ("rolling", "pending", "paused")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def manifest(candidate, drill):
    if (not isinstance(candidate, dict) or set(candidate) != {"prefix_cache", "max_batch"}
            or type(candidate["prefix_cache"]) is not bool or type(candidate["max_batch"]) is not int
            or not 1 <= candidate["max_batch"] <= 64):
        raise ValueError("supply prefix_cache (boolean) and max_batch (1 to 64) only")
    if not drill and dict(candidate, percent=0, fault_pct=0) == BASE:
        raise ValueError("configuration is identical to the baseline")
    return dict(candidate=dict(candidate, fault_pct=20 if drill else 0), policy=POLICY,
                stages=STAGES, service_sha=SERVICE)


def desired(s, count):
    result = {n: BASE for n in NODES}
    for stage in s["stages"][:count]:
        result[stage["node"]] = dict(s["candidate"], percent=stage["percent"])
    return result


class Journal:
    """One writer per fleet. Pause requests and status reads never need the rollout lock."""
    def __init__(self, root):
        self.root = root
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink() or root.stat().st_mode & 0o077:
            raise RuntimeError("controller state directory must be private, mode 0700")
        self.db = sqlite3.connect(root / "deploy.sqlite", timeout=10)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS runs(
                id TEXT PRIMARY KEY, request TEXT UNIQUE, doc TEXT NOT NULL, seal TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY, action TEXT NOT NULL);
        """)

    @contextmanager
    def lock(self):
        with (self.root / "active.lock").open("a") as fd:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("another controller is active, use pause or status") from None
            yield

    def close(self):
        self.db.close()

    def fetch(self, request=None):
        sql = "SELECT doc,seal FROM runs"
        row = (self.db.execute(sql + " WHERE request=?", (request,)) if request else
               self.db.execute(sql + " ORDER BY rowid DESC LIMIT 1")).fetchone()
        if not row:
            return None
        body = json.loads(row[0])
        if sha(body) != row[1]:
            raise ValueError("stored rollout checksum mismatch")
        return body

    def save(self, s):
        with self.db:
            self.db.execute("""INSERT INTO runs VALUES(?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET doc=excluded.doc, seal=excluded.seal""",
                (s["run_id"], s["request"], pack(s), sha(s)))

    def pause(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            s = self.fetch()
            if not s or s["state"] not in ACTIVE:
                raise ValueError("no active rollout to pause")
            if s["state"] != "paused":
                self.db.execute("INSERT OR REPLACE INTO commands VALUES(?, 'pause')", (s["run_id"],))
        return s

    def pause_requested(self, s):
        with self.db:
            return self.db.execute("DELETE FROM commands WHERE id=?", (s["run_id"],)).rowcount > 0

    def export(self, s):
        from . import report
        dest = self.root / s["run_id"]
        dest.mkdir(mode=0o700, exist_ok=True)
        write(dest / "events.json", json.dumps(s, indent=2, allow_nan=False))
        html = report.render(s)
        write(dest / "report.html", html)
        write(self.root / "latest.html", html)
        write(self.root / "latest.prom", report.prometheus(s))


class Unsafe(Exception):
    """The observed release failed a health gate."""


def validate_probe(r, revision, percent, policy):
    if (not isinstance(r, dict) or r.get("revision") != revision or
            any(type(r.get(k)) is not int or not 0 <= r[k] <= 100
                for k in ("requests", "errors", "mismatches", "exposed"))
            or r["requests"] != 100 or type(r.get("p95_ms")) not in (int, float)
            or not math.isfinite(r["p95_ms"]) or r["p95_ms"] < 0):
        raise Unsafe("incomplete or stale probe evidence")
    if r["exposed"] != percent or r["mismatches"]:
        raise Unsafe("incorrect cohort or routing decision")
    if r["errors"] > policy["max_errors"]:
        raise Unsafe(f'{r["errors"]} errors in 100 requests at {percent}% exposure')
    if r["p95_ms"] > policy["max_p95_ms"]:
        raise Unsafe("p95 request time exceeded the limit")


class Controller:
    def __init__(self, db, fleet, mode, log=None):
        self.db, self.fleet, self.mode = db, fleet, mode
        self.log = log or (lambda *_: None)
        self.s = db.fetch()

    def event(self, kind, message, node="", data=None, state=None):
        s = self.s
        s["updated_at"] = now()
        if state:
            s.update(state=state, reason=message)
        s["events"].append(dict(at=s["updated_at"], step=s["step"], kind=kind,
                                message=message, node=node, data=data or {}))
        self.db.save(s)
        self.log(kind, node, message)

    def start(self, plan, request=None, stop=None):
        if request:
            old = self.db.fetch(request)
            if old:
                if old["manifest_sha"] != sha(plan):
                    raise ValueError("request ID already used for another manifest")
                return old
        if self.s and self.s["state"] != "rolled_back":
            raise ValueError("resume or roll back the existing release before starting another")
        signer = self.fleet.signer(create=True)
        self.s = dict(plan, run_id=self.mode+"-"+uuid.uuid4().hex[:12], request=request,
                      manifest_sha=sha(plan), mode=self.mode, state="pending", step=0,
                      created_at=now(), signer=signer, events=[], nodes={}, machines={},
                      reason="", attempted=False)
        self.event("planned", "Release plan recorded", state="pending")
        return self.advance(stop)

    def check_bundle(self):
        s = self.s
        expected = {k: s[k] for k in ("candidate", "policy", "stages", "service_sha")}
        if (s["mode"] != self.mode or s["manifest_sha"] != sha(expected) or
                s["service_sha"] != SERVICE or s["signer"] != self.fleet.signer()):
            raise RuntimeError("release bundle, mode or signing key changed")

    def identity(self):
        self.check_bundle()
        s = self.s
        ids = self.fleet.doctor()
        if s["machines"] and ids != s["machines"]:
            raise RuntimeError("physical host identities changed")
        s["machines"] = ids
        self.event("ready", "Host identities and controller verified")

    def observed(self, node, op="inspect"):
        row = self.fleet.rpc(node, op)
        cfg = row["config"]
        rev = sha(cfg) if cfg is not None else "empty"
        if (row["revision"] != rev or type(row["sequence"]) is not int or row["sequence"] < 0
                or row["sequence"] < self.s["nodes"].get(node, {}).get("sequence", 0)):
            raise RuntimeError("stale or invalid target state")
        self.s["nodes"][node] = row
        return row

    def change(self, node, goal, allowed):
        observed = self.observed(node)
        if observed["revision"] == sha(goal):
            return
        if observed["revision"] not in allowed:
            raise RuntimeError(f"{node} has an unexpected revision, refusing to overwrite it")
        change = dict(config=goal, expected=observed["revision"], revision=sha(goal),
                      sequence=observed["sequence"]+1)
        self.s["attempted"] = True
        self.event("intent", f'Set exposure to {goal["percent"]}%', node, change)
        receipt = self.fleet.rpc(node, "apply", **change)
        current = self.observed(node)
        if (receipt != current or current["revision"] != change["revision"]
                or current["sequence"] != change["sequence"]):
            raise RuntimeError(f"{node} did not confirm the signed configuration")
        self.event("applied", f'Confirmed {goal["percent"]}% exposure', node, current)

    def probe(self, node, goal):
        rev, percent = sha(goal), goal["percent"]
        result = self.fleet.rpc(node, "probe", revision=rev)
        try:
            validate_probe(result, rev, percent, self.s["policy"])
        except Unsafe as exc:
            if isinstance(result, dict) and result.get("revision") == rev and str(exc) != "incomplete or stale probe evidence":
                self.event("probe", str(exc), node, dict(result, percent=percent))
            raise Unsafe(f"{node} failed health checks. {exc}") from exc
        self.event("probe", f"100 routes validated at {percent}%", node, dict(result, percent=percent))

    def advance(self, stop=None):
        s = self.s
        if not s or s["state"] not in ACTIVE:
            raise ValueError("only a pending, interrupted or paused release can resume")
        if stop is not None and not s["step"] < stop < len(s["stages"]):
            raise ValueError("pause after a future stage before the final one")
        try:
            self.identity()
            self.event("started", "Checking the last committed stage", state="rolling")
            last = desired(s, s["step"])
            upcoming = desired(s, s["step"]+1)
            for node in NODES:
                item = self.observed(node, "bootstrap")
                known = {sha(last[node])}
                # If the previous response was lost, inspect and re-gate that stage.
                if any(e["kind"] == "intent" and e["step"] == s["step"] and e["node"] == node
                       and e["data"]["revision"] == sha(upcoming[node]) for e in s["events"]):
                    known.add(sha(upcoming[node]))
                if item["revision"] == "empty" and s["step"] == 0:
                    self.change(node, BASE, {"empty"})
                elif item["revision"] not in known:
                    raise RuntimeError(f"{node} differs from the last checkpoint")
                self.probe(node, s["nodes"][node]["config"])
        except Unsafe as exc:
            if s["attempted"]:
                return self.revert(str(exc))
            self.event("paused", str(exc), state="paused")
            return s
        except (Exception, KeyboardInterrupt) as exc:
            self.event("paused", str(exc) or "Operator interruption", state="paused")
            return s
        try:
            while s["step"] < len(s["stages"]):
                if self.db.pause_requested(s) or s["step"] == stop:
                    self.event("paused", "Operator pause at a verified checkpoint", state="paused")
                    return s
                try:
                    self.fleet.guard()
                except Exception as exc:
                    self.event("paused", f"Lab readiness changed. {exc}", state="paused")
                    return s
                step = s["step"]
                before, goal = desired(s, step), desired(s, step+1)
                node = s["stages"][step]["node"]
                self.change(node, goal[node], {sha(before[node])})
                for _ in range(s["policy"]["windows"]):
                    for h in NODES:
                        self.probe(h, goal[h])
                s["step"] += 1
                self.event("verified", f'Stage {s["step"]} cleared both hosts', node)
            if self.db.pause_requested(s):
                self.event("paused", "Operator pause before final promotion", state="paused")
                return s
            self.event("promoted", "Both hosts passed at full exposure", state="promoted")
        except (Exception, KeyboardInterrupt) as exc:
            return self.revert(str(exc) or "Operator interruption")
        return s

    def revert(self, reason="Operator requested rollback"):
        s = self.s
        if not s:
            raise ValueError("no release to restore")
        if s["state"] == "rolled_back":
            return s
        self.event("rollback", reason, state="reverting")
        try:
            self.check_bundle()
        except Exception as exc:
            self.event("error", f"Restore blocked. {exc}", state="recovery_required")
            return s
        if not s["machines"]:
            self.event("rolled_back", "Cancelled before any target changes", state="rolled_back")
            return s
        problems = []
        for h in reversed(NODES):
            try:
                if not s["attempted"] and not s["nodes"].get(h):
                    continue
                # Restore a reachable peer even if another host is down.
                self.fleet.confirm_target(h, s["machines"][h])
                self.observed(h, "bootstrap")
                allowed = {"empty", sha(BASE)}
                allowed.update(e["data"]["revision"] for e in s["events"]
                               if e["kind"] == "intent" and e["node"] == h)
                self.change(h, BASE, allowed)
                self.probe(h, BASE)
                self.event("restored", "Baseline verified", h)
            except Exception as exc:
                problems.append(f"{h} {exc}")
        if problems:
            self.event("error", " | ".join(problems), state="recovery_required")
        else:
            self.event("rolled_back", reason, state="rolled_back")
        return s
