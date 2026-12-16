"""Command line and machine-readable deployment API for a private two-node lab."""
import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

from .engine import Controller, Journal, manifest
from .fleet import Demo, Fleet, NODES, HERE, pack, sha
from .lab import experiment_lock


def parse(argv, *, prog="deploy", lab_root=None):
    p = argparse.ArgumentParser(prog=prog, description=__doc__)
    commands = p.add_subparsers(dest="action", required=True)
    for name, help_text in (
        ("plan", "validate a candidate and print the immutable release plan offline"),
        ("doctor", "check IPMI readiness, SSH, host identity and Docker without deploying"),
        ("demo", "simulate a release locally"),
        ("run", "start a progressive rollout on the selected runtime"),
        ("status", "show the latest journaled state without contacting the hosts"),
        ("pause", "request a pause at the next health checkpoint"),
        ("resume", "reconcile the last checkpoint and continue"),
        ("rollback", "restore and verify baseline on each target"),
        ("remove", "remove only the lab routing containers after rollback")):
        q = commands.add_parser(name, help=help_text, allow_abbrev=False)
        if name not in ("plan", "demo"):
            g = q.add_mutually_exclusive_group(required=True)
            for mode in ("live", "docker", "demo"):
                g.add_argument("--"+mode, dest="mode", action="store_const", const=mode)
        if name in ("demo", "run", "plan"):
            q.add_argument("--manifest", type=Path, default=HERE / "default.json")
            q.add_argument("--drill", action="store_true", help="inject 503s in the candidate cohort")
            if name != "plan":
                q.add_argument("--request-id", help="idempotency key for this release")
        if name in ("run", "demo", "resume"):
            q.add_argument("--pause-after", type=int, choices=range(1, 6))
        if name in ("run", "doctor", "resume", "rollback", "remove"):
            q.add_argument("--lab-root", type=Path, default=lab_root or Path.cwd())
        if name != "plan":
            q.add_argument("--home", type=Path, default=Path.home() / "SparkDeploy")
        q.add_argument("--json", action="store_true", help="return one JSON document without progress output")
    return p.parse_args(argv)


def load_plan(a):
    if a.manifest.stat().st_size > 4096:
        raise ValueError("oversized candidate")
    def unique(items):
        if len(items) != len(dict(items)):
            raise ValueError("duplicate candidate fields")
        return dict(items)
    return manifest(json.loads(a.manifest.read_text(), object_pairs_hook=unique), a.drill)


def execute(a):
    action, mode = a.action, getattr(a, "mode", "demo")
    plan = load_plan(a) if action in ("plan", "demo", "run") else None
    if action == "plan":
        return dict(plan, manifest_sha=sha(plan)), 0
    if getattr(a, "request_id", None) is not None and not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", a.request_id):
        raise ValueError("use a nonempty request ID up to 80 characters")
    root = a.home.expanduser().resolve() / mode
    def connect():
        return (Demo if mode == "demo" else Fleet)(root, mode, getattr(a, "lab_root", Path.cwd()).resolve())
    if action == "doctor":
        checked = connect().doctor()
        return dict(mode=mode, ready=True, hosts=list(checked)), 0
    if mode == "live" and action == "run" and root.resolve().is_relative_to(a.lab_root.resolve()):
        raise ValueError("Keep the signing key outside the lab checkout. Choose another --home.")
    db = Journal(root)
    try:
        if action == "pause":
            s = db.pause()
            return dict(run_id=s["run_id"], state=s["state"], pause_requested=True), 0
        if action == "status":
            s = db.fetch()
            if not s:
                raise ValueError("no rollout in this environment")
            return s, 0

        def progress(kind, h, message):
            if not a.json and kind not in ("intent", "probe"):
                print(" ".join(filter(None, (h, message))), file=sys.stderr, flush=True)

        # A safety rollback must stay available during an independent experiment.
        with db.lock(), experiment_lock(mode == "live" and action != "rollback"):
            fleet = connect()
            c = Controller(db, fleet, mode, progress)
            if action in ("demo", "run"):
                s = c.start(plan, a.request_id, a.pause_after)
            elif action == "resume":
                s = c.advance(a.pause_after)
            elif action == "rollback":
                s = c.revert()
            else:
                if not c.s or c.s["state"] != "rolled_back":
                    raise ValueError("roll back and verify the baseline before removal")
                c.identity()
                for node in NODES:
                    if fleet.rpc(node, "remove").get("removed") is not True:
                        raise RuntimeError(f"{node} did not confirm removal")
                    c.s["nodes"].pop(node, None)
                    c.event("removed", "Dedicated service absent", node)
                s = c.s
            if s["run_id"] == db.fetch()["run_id"]:
                db.export(s)
            if not a.json:
                print("Report", root / s["run_id"] / "report.html", file=sys.stderr)
            code = {"promoted": 0, "rolled_back": 0 if action in ("rollback", "remove") else 1,
                    "paused": 2, "rolling": 2, "pending": 2}.get(s["state"], 3)
            return s, code
    finally:
        db.close()


def main(argv=None, *, prog="deploy", lab_root=None):
    os.umask(0o077)
    a = parse(argv, prog=prog, lab_root=lab_root)
    try:
        obj, code = execute(a)
        if a.json:
            print(pack(obj))
        elif "run_id" in obj:
            print(obj["run_id"], obj["state"].upper(), obj.get("reason", "Pause requested"))
        else:
            print(json.dumps(obj, indent=2))
        return code
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error,
            subprocess.SubprocessError, KeyboardInterrupt) as exc:
        detail = str(exc) or "interrupted, check status before resuming"
        if a.json:
            print(pack({"error": detail}))
        else:
            print("SparkDeploy", detail, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
