"""Check the Linux worker bootstrap as driven by an SSH client with existing aliases."""
import json
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from sparkdeploy.fleet import Fleet, SERVICE, sha
from sparkdeploy.engine import BASE
from sparkdeploy import worker


class TransportTest(unittest.TestCase):
    def test_signature_survives_two_line_protocol(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "labctl").touch()
            (path / ".lab-hosts").write_text("dev@one\nlab-two\n")
            fleet = Fleet(path, "live", path)
            fleet.signer(create=True)
            real = subprocess.run

            def intercept(cmd, **kw):
                if cmd[0] != "ssh":
                    return real(cmd, **kw)
                self.assertEqual(cmd[-2], "dev@one")
                self.assertIn("StrictHostKeyChecking=yes", cmd)
                self.assertIn("BatchMode=yes", cmd)
                self.assertEqual(shlex.split(cmd[-1])[:3], ["python3", "-I", "-B"])
                source, request = [json.loads(line) for line in kw["input"].splitlines()]
                self.assertIn("handle(msg)", source)
                self.assertNotIn("PRIVATE KEY", kw["input"])
                self.assertFalse(request["ci"])
                state = dict(key=request["public_key"], service_sha=SERVICE, sequence=0)
                n, _, body = worker.verify(path, state, request)
                self.assertEqual(n, 1)
                self.assertEqual(body["config"], BASE)
                return subprocess.CompletedProcess(cmd, 0, stdout='{"verified":true}\n')

            with patch("subprocess.run", side_effect=intercept):
                self.assertTrue(fleet.rpc("spark0", "apply", revision=sha(BASE),
                                         expected="empty", config=BASE, sequence=1)["verified"])

    def test_no_ssh_for_unqualified_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            with patch("subprocess.run") as spy:
                with self.assertRaises(ValueError):
                    Fleet(path, "live", path)
                spy.assert_not_called()
