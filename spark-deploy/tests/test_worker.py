"""Host protocol with real OpenSSH signatures and an isolated Docker test double."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from sparkdeploy import worker as w


class Docker:
    """Trace the exact CLI surface while exercising the worker's real state files."""

    def __init__(self):
        self.calls = []
        self.status = None
        self.cid = "c" * 64
        self.lose_reply = False

    def __call__(self, binary, *args, stdin="", timeout=30):
        if binary == "ssh-keygen":
            return real_command(binary, *args, stdin=stdin)
        assert binary == "docker"
        self.calls.append(args)
        op = args[0]
        if op == "info":
            return "fixture"
        if op == "ps":
            assert "name=^/sparkdeploy-ci-spark0$" in args
            return self.cid if self.status else ""
        if op == "container":
            assert args[-1] == self.cid
            return " ".join(("/" + self.name, self.status, json.dumps(self.labels)))
        if op == "build":
            assert "--network=none" in args
            assert {p.name for p in Path(args[-1]).iterdir()} == w.FILES
            Path(args[args.index("--iidfile") + 1]).write_text("sha256:" + "a" * 64)
            return ""
        if op in ("run", "start"):
            if op == "run":
                self.name = args[args.index("--name") + 1]
                self.labels = dict(args[i+1].split("=", 1)
                                   for i, v in enumerate(args) if v == "--label")
                assert args[args.index("--network") + 1] == "none"
                assert "--read-only" in args and "--cap-drop" in args
                assert not {"--privileged", "-p", "-v", "--gpus"} & set(args)
            else:
                assert args[1] == self.cid
            self.status = "running"
            self.active = {"revision": "empty", "config": None}
            return self.cid
        if op == "rm":
            assert args[-1] == self.cid
            self.status = None
            return self.cid
        assert args[:4] == ("exec", "-i", self.cid, "/route")
        if args[-1] == "apply":
            body = json.loads(stdin)
            assert set(body) == {"expected", "revision", "config"}
            assert self.active["revision"] in (body["expected"], body["revision"])
            del body["expected"]
            self.active = body
            if self.lose_reply:
                self.lose_reply = False
                raise w.Rejected("response lost")
        elif args[-1] == "probe":
            assert json.loads(stdin) == {"revision": self.active["revision"]}
            return '{"requests":100}'
        else:
            assert args[-1] == "inspect" and stdin == ""
        return json.dumps(self.active)


real_command = w.command


class WorkerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "test"
        self.key = Path(temp.name) / "id"
        self.public = self.make_key(self.key)
        self.docker = Docker()
        self.enter_patch(patch.object(w, "command", self.docker))
        self.enter_patch(patch.object(w, "ROOT", self.root))
        self.enter_patch(patch("platform.system", return_value="Linux"))
        self.files = {k: "fixture" for k in w.FILES}
        self.base = dict(node="spark0", ci=True, public_key=self.public,
                         service_sha=w.sha(w.canonical(self.files)))
        self.config = dict(max_batch=8, prefix_cache=False, fault_pct=0, percent=0)

    def enter_patch(self, obj):
        obj.start()
        self.addCleanup(obj.stop)

    @staticmethod
    def make_key(path):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-C", "test",
                        "-N", "", "-f", str(path)], check=True)
        return path.with_suffix(".pub").read_text()

    def signed(self, namespace="sparkdeploy", **changes):
        doc = dict(node="spark0", service_sha=self.base["service_sha"], sequence=1,
                   revision=w.sha(w.canonical(self.config)), config=self.config, expected="empty")
        doc.update(changes)
        payload = w.canonical(doc)
        sig = subprocess.check_output(["ssh-keygen", "-Y", "sign", "-n", namespace,
                                       "-f", str(self.key), "-"],
                                      input=payload, text=True, stderr=subprocess.PIPE)
        return dict(payload=payload, signature=sig)

    def send(self, op, **values):
        return w.handle({**self.base, "op": op, **values})

    def bootstrap(self):
        return self.send("bootstrap", files=self.files)

    def test_doctor_read_only_and_no_raw_identifier(self):
        other = self.make_key(self.key.with_name("peer"))
        def identity(key):
            with patch("platform.machine", return_value="aarch64"), patch.object(
                Path, "read_text", side_effect=["2" * 32, key]
            ):
                result = self.send("doctor", ci=False)
            self.assertEqual(result["arch"], "aarch64")
            self.assertEqual(result["docker"], "fixture")
            self.assertRegex(result["machine"], r"^[a-f0-9]{64}$")
            self.assertNotIn(key.split()[1], json.dumps(result))
            return result["machine"]

        # Two hosts cloned with the same machine ID still have distinct SSH keys.
        first = identity(self.public)
        self.assertNotEqual(first, identity(other))
        self.assertEqual(first, identity(" ".join(self.public.split()[:2]) + " different comment"))
        with self.assertRaises(w.Rejected):
            identity("ssh-ed25519 invalid-key")
        self.assertEqual([a[0] for a in self.docker.calls], ["info"] * 3)
        self.assertFalse(self.root.exists())

    def test_unknown_targets_wrong_arch_and_modified_bundle(self):
        for node in ("../other", "spark2", "spark0;echo"):
            with self.assertRaises(w.Rejected):
                self.send("doctor", node=node)
        with patch("platform.machine", return_value="x86_64"), self.assertRaises(w.Rejected):
            self.send("inspect", ci=False)
        self.assertFalse(self.root.exists())
        for changed in ({"../outside": "x"}, {"main.go": "bad"}):
            with self.assertRaisesRegex(w.Rejected, "bundle"):
                self.send("bootstrap", files={**self.files, **changed})
        self.assertFalse(self.docker.calls)
        self.assertFalse(list(self.root.rglob("state.json")))

    def test_pinned_ownership_and_recovery(self):
        self.assertEqual(self.send("remove"), {"removed": True})
        self.assertFalse(self.root.exists())
        self.assertFalse(self.docker.calls)
        self.assertEqual(self.bootstrap(), dict(revision="empty", config=None, sequence=0))
        self.bootstrap()
        self.assertEqual([c[0] for c in self.docker.calls].count("run"), 1)
        self.docker.status = "exited"
        self.bootstrap()
        self.assertEqual([c[0] for c in self.docker.calls].count("start"), 1)
        with self.assertRaisesRegex(w.Rejected, "pinned"):
            self.send("inspect", public_key=self.make_key(self.key.with_name("other")))
        with self.assertRaisesRegex(w.Rejected, "pinned"):
            self.send("remove", service_sha="a"*64)
        self.docker.labels[w.LABEL] = "foreign"
        for op in ("remove", "inspect", "bootstrap"):
            with self.assertRaisesRegex(w.Rejected, "ownership"):
                self.send(op, files=self.files)
        self.assertFalse(any(c[0] == "rm" for c in self.docker.calls))

    def test_signature_target_and_revision_binding(self):
        self.bootstrap()
        altered = self.signed()
        altered["payload"] += " "
        for packet in (altered, self.signed(namespace="different"), self.signed(node="spark1"),
                       self.signed(service_sha="b"*64), self.signed(revision="a"*64),
                       self.signed(sequence=True), self.signed(expected="d"*64)):
            with self.assertRaises(w.Rejected):
                self.send("apply", **packet)
        self.assertEqual(self.send("inspect")["sequence"], 0)
        self.assertFalse(any(c[-1] == "apply" for c in self.docker.calls))

    def test_interrupted_apply_and_replay_protection(self):
        self.bootstrap()
        signed = self.signed(sequence=7)
        self.docker.lose_reply = True
        with self.assertRaisesRegex(w.Rejected, "lost"):
            self.send("apply", **signed)
        first = self.send("inspect")
        self.assertEqual(first["sequence"], 7)
        self.assertEqual(first["config"], self.config)
        self.assertEqual(self.send("apply", **signed), first)
        self.assertEqual(self.send("probe", revision=first["revision"]), {"requests": 100})
        for bad in (self.signed(sequence=6), self.signed(sequence=7, expected=first["revision"])):
            with self.assertRaisesRegex(w.Rejected, "stale"):
                self.send("apply", **bad)
        self.assertEqual(self.send("remove"), {"removed": True})
        self.assertEqual(self.send("remove"), {"removed": True})
        self.assertEqual(self.bootstrap(), dict(sequence=7, revision="empty", config=None))

    def test_one_request_bootstrap_pipe(self):
        # Both lines can arrive before the interpreter starts.
        source = Path(w.__file__).read_text()
        raw = subprocess.check_output(
            [sys.executable, "-c", "import sys,json;exec(json.loads(sys.stdin.readline()))"],
            input=json.dumps(source) + '\n{"op":"bad","node":"spark0"}\n', text=True)
        self.assertEqual(json.loads(raw), {"error": "invalid worker operation"})
