"""Exercise the real coordinator, file exchange and release policy without SSH keys."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from sparkqual import config, controller as c, hosts
from sparkqual.demo import simulate
from sparkqual.__main__ import cli


class FakeNode:
    override = ""
    sessions = []

    def __init__(self, h):
        self.h = h
        self.n = 0
        self.closed = False
        self.sessions.append(self)

    def open(self):
        if self.h == "spark1" and self.override == "busy":
            raise RuntimeError("a GPU is busy")
        return dict(gpu="fake GB10", device_id="same" if self.override == "same" else self.h,
                    driver="new" if self.override == "driver" else "old",
                    kernel="k", docker="d", ram_free_gib=50)

    def prepare(self, cfg):
        self.cfg = cfg
        self.image = "other" if self.override == "image" and self.h == "spark1" else "same"
        if self.override == "both":
            self.image = "drift"
        return {"images": {cfg[k]["image"]: dict(id=self.image) for k in config.VARIANTS},
                "files": {"M": "match"}}

    def trial(self, variant):
        if self.override == "midrun" and self.n == 2:
            raise RuntimeError("server failed")
        row = simulate(self.h, self.n // 2, variant, self.cfg, "healthy")
        self.n += 1
        if self.override != "sim":
            row.pop("simulated")
        return dict(row, gpu_seconds=30.0, image_id=self.image)

    def close(self, abort=False):
        self.closed = True


class TestCoordinator(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lab = Path(tmp.name)
        self.base = self.lab / "results"
        ctl = self.lab / "labctl"
        ctl.write_text("""#!/bin/sh
[ "$*" = "readiness" ] || exit 1
echo '{"ready":true,"blockers":[]}'
""")
        ctl.chmod(0o755)
        FakeNode.override, FakeNode.sessions = "", []
        self.cfg = config.load(config.DEFAULT)

    def run_case(self, **kwargs):
        with redirect_stdout(StringIO()):
            result = c.run(self.cfg, self.base, self.lab, factory=FakeNode, **kwargs)
        self.assertTrue(all(n.closed for n in FakeNode.sessions))
        return c.read_report(self.base, result["run_id"])

    def test_four_scenarios_and_replay(self):
        for key, code in zip(config.SCENARIOS, (0, 1, 1, 2)):
            with self.subTest(key=key), redirect_stdout(StringIO()):
                args = ["--results", str(self.base)]
                self.assertEqual(cli(["demo", "--scenario", key, *args]), code)
                newest = max(self.base.glob("*/run.json"), key=lambda p: p.stat().st_mtime_ns)
                self.assertEqual(cli(["replay", newest.parent.name, *args]), code)
                self.assertIn("Simulated", (self.base / "demo.html").read_text())
                self.assertTrue((self.base / "demo.prom").exists())
                with self.assertRaises(ValueError):
                    c.record_decision(self.base, "promote", newest.parent.name)
        self.assertFalse((self.base / "approved.json").exists())

    def test_mismatch_or_interruption_disqualifies_run(self):
        for override in ("busy", "same", "image", "sim", "midrun"):
            with self.subTest(override=override):
                FakeNode.override = override
                obj = self.run_case(live=True)
                self.assertEqual(obj["gate"]["verdict"], "error")
                self.assertEqual(len(obj["rows"]), 4 if override == "midrun" else 0)
                with self.assertRaises(ValueError):
                    c.record_decision(self.base, "promote", obj["run_id"])

    def test_hardware_flow_fixture(self):
        record = self.run_case(live=True)
        self.assertEqual(record["gate"]["verdict"], "pass")
        self.assertEqual(len(record["rows"]), 24)
        self.assertAlmostEqual(record["gpu_hours"], 0.2)
        for h in hosts.HOSTS:
            first = [i["variant"] for i in record["rows"] if i["host"] == h and i["phase"] == 0]
            self.assertEqual(first.count("baseline"), 3)
            self.assertEqual(first.count("candidate"), 3)
        self.assertEqual(record["rows"][0]["variant"], record["rows"][3]["variant"])
        self.assertTrue((self.base / record["run_id"] / "environment.json").exists())
        self.assertFalse((self.base / "approved.json").exists())
        c.record_decision(self.base, "promote", record["run_id"])
        second = self.run_case(live=True, previous=record)
        c.record_decision(self.base, "promote", second["run_id"])
        current = c.record_decision(self.base, "rollback")
        self.assertEqual(current["run_id"], record["run_id"])
        for drift in ("both", "driver"):
            FakeNode.override = drift
            r = self.run_case(live=True, previous=record)
            self.assertIn("replay refused", r["gate"]["reasons"][0])
        with self.assertRaises(ValueError):
            c.record_decision(self.base, "rollback")

    def test_smoke_no_approval_or_altered_evidence(self):
        r = self.run_case(live=True, smoke=True)
        self.assertEqual(r["gate"]["verdict"], "inconclusive")
        with self.assertRaises(ValueError):
            c.record_decision(self.base, "promote", r["run_id"])
        path = self.base / r["run_id"] / "run.json"
        path.write_text(path.read_text().replace("inconclusive", "pass"))
        with self.assertRaisesRegex(ValueError, "evidence"):
            c.read_report(self.base, r["run_id"])

    def test_explicit_wrong_lab_root_does_not_use_default_aliases(self):
        with patch("subprocess.Popen") as ssh:
            for path in (self.base, self.lab / "missing"):
                with self.assertRaisesRegex(ValueError, "labctl"):
                    cli(["run", "--live", "--lab-root", str(path), "--results", str(self.base)])
            ssh.assert_not_called()

    def test_host_inventory_and_ipmi_guards(self):
        (self.lab / ".lab-hosts").write_text("dev@spark-a\nspark-b\n")
        self.assertEqual(hosts.targets(self.lab)["spark0"], "dev@spark-a")
        for bad in ("a\na", "target\n--oops", "a\nb\nc", "a\nb;ls"):
            (self.lab / ".lab-hosts").write_text(bad)
            with self.assertRaises(ValueError):
                hosts.targets(self.lab)
        def answer(x):
            return subprocess.CompletedProcess([], 0, stdout=json.dumps(x))
        ready = {"ready": True, "blockers": []}
        for bad in (None, [], {}, {"ready": True}, {"ready": 1, "blockers": []},
                    {"ready": True, "blockers": ["private"]}, {"ready": False, "blockers": []}):
            with patch("subprocess.run", return_value=answer(bad)):
                with self.assertRaisesRegex(RuntimeError, "readiness") as exc:
                    hosts.lab_check(self.lab, False)
                self.assertNotIn("private", str(exc.exception))
        guests = {name: {"ok": True} for name in ("node-arm-01", "node-x86-01")}
        with patch("subprocess.run", side_effect=[answer(ready), answer(guests)]) as spy:
            self.assertEqual(hosts.lab_check(self.lab, True),
                             ["labctl readiness", "labctl test all"])
            self.assertTrue(all(x.kwargs["stderr"] == subprocess.DEVNULL for x in spy.call_args_list))
        with patch("subprocess.run", side_effect=[answer(ready), answer({})]):
            with self.assertRaisesRegex(RuntimeError, "both guests"):
                hosts.lab_check(self.lab, True)

    def test_readiness_change_between_trials_blocks_approval(self):
        with patch.object(c, "lab_check", side_effect=[["labctl readiness"], [], RuntimeError("busy")]):
            result = self.run_case(live=True)
        self.assertEqual(result["gate"]["verdict"], "error")
        self.assertEqual(len(result["rows"]), 2)
        with self.assertRaises(ValueError):
            c.record_decision(self.base, "promote", result["run_id"])

    def test_profile_rejects_untrusted_options(self):
        for key, bad in (("image", "--privileged"), ("image", "vllm:latest"),
                         ("prefix_cache", "no"), ("port", "8000")):
            cfg = config.load(config.DEFAULT)
            cfg["baseline"][key] = bad
            with self.assertRaises(ValueError):
                config.validate(cfg)
        cfg = config.load(config.DEFAULT, "test/image:tag")
        self.assertFalse(cfg["candidate"]["prefix_cache"])
        cfg["rounds"] = 3
        with self.assertRaises(ValueError):
            config.validate(cfg)

    def test_real_worker_protocol_with_stubbed_hardware(self):
        # Run the actual standalone worker through stdin like SSH. Only replace
        # the hardware-facing functions. No Python services remain after close.
        host = hosts.Host("unused")
        host.cmd = [sys.executable, "-u", "-c", host.cmd[-1].split(" -c ", 1)[1].strip("'")]
        src = (hosts.HERE / "worker.py").read_text()
        mock = f"""
ROOT = Path({str(self.lab)!r})
def inspect_host(): return dict(device_id='a',gpu='GB10',driver='42')
gpu_info = inspect_host
def ensure_image(ref): return {{'id':'test-id'}}
def ensure_model(spec): return ROOT, {{'test':'value'}}
def trial(spec, variant, path, image, source):
    compile(source, 'bench.py', 'exec')
    return {{'variant':variant,'image_id':image,'bytes':len(source)}}
"""
        modified = src.replace('if __name__ == "__main__":', mock + '\nif __name__ == "__main__":')
        self.addCleanup(host.close)
        with patch.object(Path, "read_text", return_value=modified):
            self.assertEqual(host.open()["gpu"], "GB10")
        self.assertEqual(host.prepare(self.cfg)["files"], {"test": "value"})
        self.assertGreater(host.trial("candidate")["bytes"], 1000)
