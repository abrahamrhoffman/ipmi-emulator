"""Adversarial release transitions on a durable local deployment fixture."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from build import build
from sparkdeploy.engine import Controller, Journal, BASE, POLICY, Unsafe, manifest, validate_probe
from sparkdeploy.fleet import NODES, Demo, Fleet, inventory, lab_guard, pack, sha, write

PLAN = manifest(dict(max_batch=16, prefix_cache=True), False)
FAULT = manifest(dict(max_batch=16, prefix_cache=True), True)


class Crash(BaseException):
    """Model an abrupt stop without running controller error handlers."""


class TestRollout(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = Journal(self.home / "demo")
        self.addCleanup(self.db.close)
        self.fleet = Demo(self.db.root)
        self.c = Controller(self.db, self.fleet, "demo")

    def test_six_gates_and_verified_restore(self):
        s = self.c.start(PLAN)
        self.assertEqual((s["state"], s["step"]), ("promoted", 6))
        self.assertEqual(sum(e["data"]["requests"] for e in s["events"] if e["kind"] == "probe"), 2600)
        self.assertTrue(all(v["config"]["percent"] == 100 for v in s["nodes"].values()))
        with self.assertRaises(ValueError):
            self.c.start(PLAN)
        self.c.revert()
        self.assertTrue(all(v["config"] == BASE for v in self.c.s["nodes"].values()))
        self.assertEqual(self.c.revert(), self.db.fetch())

    def test_bad_canary_never_reaches_peer(self):
        s = self.c.start(FAULT)
        self.assertEqual((s["state"], s["step"]), ("rolled_back", 0))
        self.assertEqual(sum(e["data"]["errors"] for e in s["events"] if e["kind"] == "probe"), 2)
        self.assertTrue(all(e["data"]["config"] == BASE for e in s["events"]
                            if e["kind"] == "intent" and e["node"] == "spark1"))
        self.assertTrue(all(n["config"] == BASE for n in s["nodes"].values()))

    def test_pause_across_process_boundary(self):
        s = self.c.start(PLAN, stop=1)
        self.assertEqual(s["state"], "paused")
        seq = s["nodes"]["spark0"]["sequence"]
        new = Controller(self.db, self.fleet, "demo")
        result = new.advance(stop=2)
        self.assertEqual(result["step"], 2)
        self.assertEqual(seq, result["nodes"]["spark0"]["sequence"])
        self.assertEqual(new.advance()["state"], "promoted")

    def test_another_operator_can_pause_but_not_race_writer(self):
        other = Journal(self.db.root)
        self.addCleanup(other.close)
        def log(kind, *_):
            if kind == "applied" and self.c.s["nodes"]["spark0"]["config"]["percent"] == 10:
                with self.assertRaisesRegex(RuntimeError, "active"):
                    with other.lock():
                        self.fail()
                other.pause()
        with self.db.lock():
            self.c.log = log
            s = self.c.start(PLAN)
        self.assertEqual((s["state"], s["step"]), ("paused", 1))

    def test_replayed_request_and_collision(self):
        s = self.c.start(FAULT, request="rollout-1")
        with patch.object(self.fleet, "rpc", side_effect=AssertionError):
            self.assertEqual(self.c.start(FAULT, "rollout-1"), s)
            with self.assertRaisesRegex(ValueError, "already used"):
                self.c.start(PLAN, "rollout-1")

    def test_reconcile_lost_ack_does_not_repeat_mutation(self):
        original = self.fleet.rpc
        def lost(h, op, **kw):
            row = original(h, op, **kw)
            if op == "apply" and kw["config"]["percent"] == 10:
                raise Crash()
            return row
        with patch.object(self.fleet, "rpc", side_effect=lost), self.assertRaises(Crash):
            self.c.start(PLAN)
        self.assertEqual(self.db.fetch()["step"], 0)
        new = Controller(self.db, self.fleet, "demo")
        resumed = new.advance(stop=1)
        self.assertEqual(resumed["step"], 1)
        self.assertEqual(resumed["nodes"]["spark0"]["sequence"], 2)

    def test_unknown_revision_never_overwritten(self):
        self.c.start(PLAN, stop=1)
        cfg = dict(BASE, percent=75, max_batch=48)
        write(self.db.root / "spark0.json", pack(dict(config=cfg, revision=sha(cfg), sequence=99)))
        self.assertEqual(self.c.advance()["state"], "paused")
        self.assertEqual(self.c.revert()["state"], "recovery_required")
        self.assertEqual(self.fleet.rpc("spark0", "inspect")["config"], cfg)

    def test_partial_rollback_is_retriable(self):
        self.c.start(PLAN)
        def unreachable(node, machine):
            if node == "spark1":
                raise RuntimeError("offline")
        with patch.object(self.fleet, "confirm_target", side_effect=unreachable):
            s = self.c.revert()
            self.assertEqual(s["state"], "recovery_required")
            self.assertEqual(s["nodes"]["spark0"]["config"], BASE)
            self.assertEqual(s["nodes"]["spark1"]["config"]["percent"], 100)
        self.assertEqual(self.c.revert()["state"], "rolled_back")

    def test_abort_on_lost_health_signal(self):
        original = self.fleet.rpc
        def wrong(h, op, **kw):
            data = original(h, op, **kw)
            if op == "probe" and data["exposed"] == 50:
                del data["p95_ms"]
            return data
        with patch.object(self.fleet, "rpc", side_effect=wrong):
            s = self.c.start(PLAN)
        self.assertEqual((s["state"], s["step"]), ("rolled_back", 2))
        self.assertIn("incomplete", s["reason"])

    def test_pause_on_ipmi_maintenance_or_identity_change(self):
        with patch.object(self.fleet, "guard", side_effect=[None, RuntimeError("maintenance")]):
            s = self.c.start(PLAN)
        self.assertEqual((s["state"], s["step"]), ("paused", 1))
        with patch.object(self.fleet, "doctor", return_value={"spark0": "moved"}):
            self.assertEqual(self.c.advance()["state"], "paused")
            self.assertIn("identities", self.c.s["reason"])

    def test_corruption_detected(self):
        self.c.start(PLAN, stop=1)
        with self.db.db:
            self.db.db.execute("UPDATE runs SET doc='{}'")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.db.fetch()

    def test_bad_manifests(self):
        for candidate in ([], {"prefix_cache": 1, "max_batch": 4},
                          {"prefix_cache": False, "max_batch": 8},
                          {"prefix_cache": True, "max_batch": 65},
                          dict(PLAN["candidate"], command="anything")):
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                manifest(candidate, False)

    def test_invalid_probes(self):
        good = dict(requests=100, revision="a", exposed=10, mismatches=0, errors=0, p95_ms=0.3)
        for k, bad in (("requests", 99), ("errors", 1), ("mismatches", 1), ("exposed", 11),
                       ("p95_ms", float("nan")), ("p95_ms", 101), ("revision", "b"),
                       ("exposed", True), ("p95_ms", -0.1)):
            with self.subTest(k=k), self.assertRaises(Unsafe):
                validate_probe({**good, k: bad}, "a", 10, POLICY)

    def test_inventory_and_physical_host_checks(self):
        with self.assertRaises(ValueError):
            inventory(self.home)
        (self.home / "labctl").touch()
        self.assertEqual(list(inventory(self.home).values()), list(NODES))
        f = self.home / ".lab-hosts"
        for v in ("a\na", "a\n--host", "a\nb\nc", "a\nb;whoami"):
            f.write_text(v)
            with self.assertRaises(ValueError):
                inventory(self.home)
        f.write_text("a@host-a\nhost-b\n")
        fleet = Fleet(self.db.root, "live", self.home)
        self.assertEqual(fleet.hosts["spark0"], "a@host-a")
        def reply(obj):
            return subprocess.CompletedProcess([], 0, stdout=pack(obj))
        online = reply({k: {"online": True} for k in NODES})
        with patch("subprocess.run", side_effect=[online, reply([{"state": "running"}])]):
            with self.assertRaisesRegex(RuntimeError, "active"):
                lab_guard(self.home)
        with patch("subprocess.run", side_effect=[online, reply([])]), patch.object(
                fleet, "rpc", return_value={"machine": "same-machine"}):
            with self.assertRaisesRegex(RuntimeError, "distinct"):
                fleet.doctor()

    def test_zipapp_runs_offline_and_requires_explicit_runtime(self):
        app = self.home / "deployment app.pyz"
        self.assertEqual(build(app), build(self.home / "rebuild.pyz"))
        def run(*args):
            return subprocess.run([sys.executable, "-I", str(app), *args, "--json", "--home",
                                   str(self.home)], text=True, cwd=self.home, capture_output=True, timeout=20)
        self.assertEqual(run("run").returncode, 2)
        self.assertEqual(run("doctor", "--live").returncode, 3)
        self.assertEqual(run("demo", "--drill").returncode, 1)
        self.assertEqual(json.loads(run("status", "--demo").stdout)["state"], "rolled_back")
        self.assertEqual(run("demo", "--pause-after", "1").returncode, 2)
        self.assertEqual(run("resume", "--demo").returncode, 0)
        self.assertEqual(run("rollback", "--demo").returncode, 0)
        self.assertEqual(run("remove", "--demo").returncode, 0)
        self.assertFalse((self.home / "live").exists())
