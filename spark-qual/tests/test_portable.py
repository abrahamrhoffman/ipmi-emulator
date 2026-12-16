"""The zipapp should work from a Mac checkout without an installed package."""
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile

from build import build
from sparkqual.config import version


class PortableTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.app = self.home / "with spaces" / "SparkQual.pyz"
        self.app.parent.mkdir()
        self.rev = "1" * 40
        self.sha = build(self.app, self.rev)

    def launch(self, *args):
        return subprocess.run([sys.executable, "-I", str(self.app), *args], cwd=self.home,
                              capture_output=True, text=True, timeout=30,
                              env=dict(os.environ, HOME=str(self.home)))

    def test_reproducible_and_private(self):
        self.assertEqual(self.sha, build(self.home / "again.pyz", self.rev))
        with zipfile.ZipFile(self.app) as z:
            self.assertTrue(all(n == "__main__.py" or
                                (n.startswith("sparkqual/") and n.endswith((".py", "profile.json")))
                                for n in z.namelist()))
        demo = self.launch("demo", "--scenario", "regression")
        self.assertEqual(demo.returncode, 1, demo.stderr)
        path = self.home / "SparkQual" / "results"
        result = json.loads(next(path.glob("*/run.json")).read_text())
        self.assertEqual(result["source_commit"], self.rev)
        self.assertEqual(result["tool_sha256"], version())
        self.assertIn("SparkQual.pyz", (path / "demo.html").read_text())
        replay = self.launch("replay", result["run_id"])
        self.assertEqual(replay.returncode, 1, replay.stderr)
        self.assertIn("Simulation FAIL", replay.stdout)
        self.assertFalse((path / "live.html").exists())

    def test_hardware_requires_lab_checkout(self):
        for args in (["doctor"], ["smoke", "--live"], ["run", "--live"]):
            with self.subTest(args=args):
                p = self.launch(*args)
                self.assertEqual(p.returncode, 3, p.stderr)
                self.assertIn("labctl", p.stderr)
