"""Client output, saved qualification status and portable access without SSH."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from build import build
from sparkqual import controller
from sparkqual.__main__ import cli


class InterfaceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.results = Path(tmp.name).resolve() / "local results"
        home = patch.dict("os.environ", HOME=tmp.name)
        home.start()
        self.addCleanup(home.stop)

    def invoke(self, code, *args):
        out, err = StringIO(), StringIO()
        dest = [] if args[0] == "doctor" else ["--results", str(self.results)]
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(cli([*args, "--json", *dest]), code, err.getvalue())
        self.progress = err.getvalue()
        return json.loads(out.getvalue())

    def test_verdict_codes_progress_and_replay(self):
        for scenario, code, verdict in (("healthy", 0, "pass"), ("regression", 1, "fail"),
                                        ("noisy", 2, "inconclusive")):
            run = self.invoke(code, "demo", "--scenario", scenario)
            self.assertIn(run["run_id"], self.progress)
            self.assertEqual(run["verdict"], verdict)
            self.assertEqual(run["mode"], "demo")
            self.assertFalse(run["smoke"])
            self.assertEqual(set(run), {"mode", "run_id", "verdict", "smoke", "report",
                                        "replay_of", "reasons", "reason_count"})
            self.assertIn("./labctl qualify replay " + run["run_id"], Path(run["report"]).read_text())
            with patch("subprocess.Popen", side_effect=AssertionError("status must be offline")):
                self.assertEqual(self.invoke(0, "status", run["run_id"]), run)
            replay = self.invoke(code, "replay", run["run_id"])
            self.assertEqual(replay["replay_of"], run["run_id"])
            self.assertNotEqual(replay["run_id"], run["run_id"])

    def test_status_rejects_altered_evidence_and_invalid_ids(self):
        run = self.invoke(0, "demo")
        path = Path(run["report"]).with_name("run.json")
        path.write_text(path.read_text().replace('"pass"', '"fail"'))
        self.assertIn("changed", self.invoke(3, "status", run["run_id"])["error"])
        self.assertIn("invalid run ID", self.invoke(3, "status", "../")["error"])

    def test_live_summaries_exclude_private_fields(self):
        with patch.object(controller, "doctor", return_value={"spark0": {"device_id": "private"}}):
            self.assertEqual(self.invoke(0, "doctor"),
                             dict(mode="live", ready=True, hosts=["spark0"]))
        ident = "20261216T010101Z-1234abcd"
        record = dict(run_id=ident, mode="live", smoke=True, config={"private": True},
                      gate=dict(verdict="inconclusive", reasons=["x" * 512] * 10))
        with patch.object(controller, "run", return_value=record):
            smoke = self.invoke(2, "smoke", "--live")
            self.assertEqual(smoke["reasons"], ["x" * 256] * 8)
            self.assertEqual(smoke["reason_count"], 10)
            self.assertTrue(smoke["smoke"])
            record.update(smoke=False, gate=dict(verdict="error", reasons=["unavailable"]))
            self.assertEqual(self.invoke(3, "run", "--live")["verdict"], "error")
        with patch.object(controller, "record_decision", return_value=dict(run_id=ident, model="private")):
            for command in (("promote", ident), ("rollback",)):
                change = self.invoke(0, *command)
                self.assertEqual(change["run_id"], ident)
                self.assertTrue(change["local_only"])
                self.assertNotIn("model", change)

    def test_portable_status_reads_source_results(self):
        run = self.invoke(1, "demo", "--scenario", "regression")
        app = self.results / "SparkQual.pyz"
        build(app, None)
        output = subprocess.check_output([sys.executable, "-I", str(app), "status", run["run_id"],
                                          "--results", str(self.results), "--json"], timeout=30)
        self.assertEqual(json.loads(output), run)
