"""Exercise authenticated readiness with a disposable job database and no lab traffic."""
from functools import partial
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from lab import controller

# The dashboard assets exist only in the web image.
with patch("fastapi.staticfiles.StaticFiles", partial(StaticFiles, check_dir=False)):
    from lab import api


ARM, X86 = controller.NODES
URL = "/api/v1/readiness"


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        connect = sqlite3.connect
        self.replace(sqlite3, "connect", side_effect=lambda _, **kw: connect(Path(tmp.name) / "lab.db", **kw))
        api.query("CREATE TABLE jobs(state TEXT, result TEXT)")
        self.idle = dict(name=ARM, provision_state="active", maintenance=False, target_provision_state=None)
        self.absent = dict(name=X86, provision_state="absent")
        self.ironic = self.replace(controller, "ironic", return_value=[self.idle, self.absent])
        self.worker = self.replace(controller, "worker", side_effect=lambda name: {"node_name": name})
        self.replace(Path, "read_bytes", return_value=b"fixture")
        self.client = TestClient(api.app)
        self.addCleanup(self.client.close)

    def replace(self, obj, attr, **kwargs):
        p = patch.object(obj, attr, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def check(self, ready, reason=None):
        response = self.client.get(URL, auth=("viewer", "fixture"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        data = response.json()
        self.assertEqual(set(data), {"ready", "blockers"})
        self.assertIs(data["ready"], ready)
        self.assertIsInstance(data["blockers"], list)
        self.assertEqual(bool(data["blockers"]), not ready)
        if reason:
            self.assertIn(reason, " ".join(data["blockers"]))
        self.assertNotIn("private", response.text)

    def test_authenticated_fresh_pair(self):
        self.assertEqual(self.client.get(URL).status_code, 401)
        self.worker.assert_not_called()
        with patch.object(api, "latest", [{"online": False}]):
            for state in ("enroll", "manageable", "available", "active"):
                self.idle["provision_state"] = state
                self.check(True)
        self.assertEqual(self.worker.call_count, 8)
        self.assertEqual(self.ironic.call_count, 4)

    def test_aged_active_and_unknown_jobs_block_without_exposing_history(self):
        api.query("INSERT INTO jobs VALUES ('running', 'private')")
        for state in ("done", "interrupted", "failed") * 9:
            api.query("INSERT INTO jobs VALUES (?, 'private')", state)
        self.assertEqual(len(api.jobs()), 25)
        self.assertNotIn("running", [j["state"] for j in api.jobs()])
        for state in ("running", "queued", "private", None):
            api.query("UPDATE jobs SET state=? WHERE rowid=1", state)
            self.check(False, "jobs")
        api.query("UPDATE jobs SET state='done' WHERE rowid=1")
        self.check(True)
        api.query("DROP TABLE jobs")
        self.check(False, "jobs")

    def test_malformed_or_busy_ironic(self):
        for change in ({"provision_state": "cleaning"}, {"provision_state": "unknown"},
                       {"provision_state": "private"}, {"maintenance": True},
                       {"maintenance": 0}, {"target_provision_state": "private"},
                       {"name": "private"}):
            with self.subTest(change=change):
                self.ironic.return_value = [dict(self.idle, **change), self.absent]
                self.check(False, ARM)
        for records in ([{"name": ARM, "provision_state": "active"}, self.absent],
                        [self.absent], [self.idle, self.idle], [self.idle, self.idle, self.absent]):
            self.ironic.return_value = records
            self.check(False, "Ironic")
        self.ironic.side_effect = RuntimeError("private diagnostics")
        self.check(False, "Ironic")

    def test_offline_duplicate_or_misidentified_workers(self):
        for result in ({"node_name": X86}, {"node_name": "private"}, {}):
            self.worker.side_effect = None
            self.worker.return_value = result
            self.check(False, ARM)
        self.worker.side_effect = RuntimeError("private error")
        self.check(False, "offline")


if __name__ == "__main__":
    unittest.main()
