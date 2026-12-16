"""Host-side contract tests. No Docker socket, devices or downloads are used."""
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sparkqual import worker
from sparkqual.worker import capture


CID = "a" * 64
IMAGE = "sha256:" + "b" * 64
REF = "vllm/vllm-openai:test"
WORKLOAD = {"model": "test", "concurrency": 2, "seed": 13}
SPEC = {"workload": WORKLOAD, "candidate": {"prefix_cache": True},
        "baseline": {"prefix_cache": False}}
WEIGHTS = b"tiny test fixture"
MODEL = {"repo": "example/tiny", "revision": "c" * 40,
         "sha256": hashlib.sha256(WEIGHTS).hexdigest()}


class WorkerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.patch(worker, "ROOT", self.root)
        self.capture = self.patch(worker, "capture")
        self.fetch = self.patch(worker.urllib.request, "urlopen")

    def patch(self, *args, **kwargs):
        replacement = patch.object(*args, **kwargs)
        self.addCleanup(replacement.stop)
        return replacement.start()

    def test_doctor_reads_only_and_does_not_create_worker_state(self):
        with patch.object(worker, "ROOT", self.root / "unused"), \
                patch.object(worker.sys, "argv", ["-c", "--doctor"]), \
                patch.object(worker, "inspect_host", return_value={"gpu": "GB10"}), \
                patch.object(worker, "emit") as emit:
            worker.main()
        emit.assert_called_once_with({"gpu": "GB10"})
        self.assertFalse(list(self.root.iterdir()))

    def test_docker_diagnostics_are_not_saved_in_reports(self):
        # Exercise capture itself, not the Docker stub installed for worker tests.
        with patch.object(worker.subprocess, "run", return_value=SimpleNamespace(
                stdout="private", stderr="private", returncode=1)):
            with self.assertRaisesRegex(RuntimeError, "docker pull failed") as exc:
                capture("docker", "pull", REF)
        self.assertNotIn("private", str(exc.exception))

    def test_variants_use_only_private_inference_container(self):
        commands = []
        for variant in ("baseline", "candidate"):
            args = worker.command("sparkqual-test", IMAGE, self.root, WORKLOAD, SPEC[variant])
            commands.append(args)
            self.assertEqual(args[:3], ["docker", "run", "-d"])
            self.assertIn("--pull=never", args)
            self.assertIn("--cap-drop=ALL", args)
            self.assertIn("--security-opt=no-new-privileges", args)
            self.assertIn("HF_HUB_OFFLINE=1", args)
            self.assertEqual(args.count("--mount"), 1)
            self.assertTrue({"-v", "--volume", "-p", "--publish", "--privileged",
                             "--pid", "--ipc", "--device"}.isdisjoint(args))
            for flag, target in (("--network", "none"), ("--host", "127.0.0.1"),
                                 ("--gpus", "all"), ("--max-num-seqs", "2"),
                                 ("--mount", f"type=bind,src={self.root},dst=/model,readonly"),
                                 ("--label", worker.LABEL + "=1")):
                self.assertEqual(args[args.index(flag) + 1], target)
            self.assertEqual(args[args.index(IMAGE)+1:args.index(IMAGE)+3], ["serve", "/model"])
        off, on = commands
        off.remove("--no-enable-prefix-caching")
        on.remove("--enable-prefix-caching")
        self.assertEqual(off, on)

    def test_memory_guard_stops_before_docker(self):
        read = self.patch(Path, "read_text")
        read.return_value = "MemTotal: 134217728 kB\nMemAvailable: 34603008 kB\n"
        with self.assertRaisesRegex(RuntimeError, "available"):
            worker.trial(SPEC, "candidate", self.root, IMAGE, "")
        self.capture.assert_not_called()

    def test_busy_or_unreadable_gpu_refused(self):
        self.patch(Path, "read_text", return_value="MemTotal: 134217728 kB\nMemAvailable: 67108864 kB\n")
        for response in ("283\n457", "[Not Supported]"):
            self.capture.return_value = response
            with self.assertRaisesRegex(RuntimeError, "compute process"):
                worker.available()
        self.capture.return_value = ""
        self.assertEqual(worker.available(), 64)
        self.assertTrue(all(c.args[0] == "nvidia-smi" for c in self.capture.call_args_list))

    def test_only_physical_gb10_is_eligible(self):
        self.patch(worker.platform, "machine", return_value="x86_64")
        with self.assertRaisesRegex(RuntimeError, "physical"):
            worker.inspect_host()
        self.capture.assert_not_called()
        for data in ("A100, GPU-x, 555", "GB10, ?, 599", "GB10, GPU-x, 590\nGB10, GPU-y, 590"):
            self.capture.return_value = data
            with self.assertRaises(RuntimeError):
                worker.gpu_info()
        self.capture.return_value = "NVIDIA GB10, GPU-unique, 590.0"
        device = worker.gpu_info()
        self.assertNotIn("GPU-unique", json.dumps(device))
        self.assertEqual(device["driver"], "590.0")

    def test_only_arm64_content_ids_accepted(self):
        for data in (IMAGE + " amd64 []", "bad arm64 []", "sha256:123 arm64 []"):
            self.capture.return_value = data
            with self.assertRaises(RuntimeError):
                worker.ensure_image(REF)
        self.capture.return_value = IMAGE + ' arm64 null'
        self.assertEqual(worker.ensure_image(REF), {"id": IMAGE, "digests": []})
        self.assertTrue(all(c.args[:3] == ("docker", "image", "inspect")
                            for c in self.capture.call_args_list))

    def test_pull_checks_disk_space_and_reinspects(self):
        disk = self.patch(worker.shutil, "disk_usage", return_value=SimpleNamespace(free=34*worker.GIB))
        self.capture.side_effect = ["", str(self.root)]
        with self.assertRaisesRegex(RuntimeError, "GiB"):
            worker.ensure_image(REF)
        self.assertEqual(self.capture.call_count, 2)
        self.capture.reset_mock()
        disk.return_value = SimpleNamespace(free=90*worker.GIB)
        self.capture.side_effect = ["", str(self.root), "", IMAGE + ' arm64 ["repo@digest"]']
        self.assertEqual(worker.ensure_image(REF), {"id": IMAGE, "digests": ["repo@digest"]})
        self.assertEqual(self.capture.call_args_list[2].args,
                         ("docker", "pull", "--platform", "linux/arm64", REF))

    def test_model_cache_is_verified_on_each_prepare(self):
        def fetch(url, timeout):
            self.assertTrue(url.startswith(f"https://huggingface.co/example/tiny/resolve/{MODEL['revision']}/"))
            return io.BytesIO(WEIGHTS if url.endswith(".safetensors") else b"{}")
        self.fetch.side_effect = fetch
        path, checksums = worker.ensure_model(MODEL)
        self.assertEqual(set(checksums), set(worker.FILES))
        self.assertEqual(path, self.root / "models" / MODEL["revision"])
        self.assertEqual(checksums["model.safetensors"], MODEL["sha256"])
        self.fetch.reset_mock()
        self.assertEqual(worker.ensure_model(MODEL), (path, checksums))
        (path / "model.safetensors").write_bytes(b"modified")
        with self.assertRaisesRegex(RuntimeError, "cached model SHA-256"):
            worker.ensure_model(MODEL)
        self.fetch.assert_not_called()

    def test_corrupt_download_never_becomes_a_model(self):
        self.fetch.side_effect = lambda *a, **kw: io.BytesIO(b"{}")
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            worker.ensure_model(MODEL)
        self.assertFalse(list(self.root.rglob("*.partial")))
        self.assertFalse(list(self.root.rglob("*.safetensors")))

    def run_trial(self, *, running=True, label="1", client_fails=False):
        self.patch(worker, "available", return_value=60)
        self.patch(worker, "telemetry", return_value={"temperature_c": 48})
        def docker(*args, **kwargs):
            self.assertEqual(args[0], "docker")
            if args[1] == "run":
                self.name = args[args.index("--name") + 1]
                self.assertRegex(self.name, "^sparkqual-[0-9a-f]{32}$")
                return CID
            if args[1] == "inspect":
                if args[-1] == CID:
                    return "true" if running else "false"
                self.assertEqual(args[-1], self.name)
                self.assertIn(worker.LABEL, args[-2])
                return label
            if args[1:3] == ("exec", CID):
                self.assertIn("127.0.0.1:8000/health", args[-1])
                return "ok"
            if args[1:4] == ("exec", "-i", CID):
                program = kwargs["data"]
                compile(program, "<client>", "exec")
                self.assertIn("http://127.0.0.1:8000/v1", program)
                if client_fails:
                    raise RuntimeError("stream failed")
                return '{"correct":true,"tokens_s":42}'
            if args[1] == "logs":
                self.assertEqual(args[-1], self.name)
                return "server log"
            self.assertEqual(args[1:], ("rm", "-f", self.name))
            return self.name

        self.capture.side_effect = docker
        return worker.trial(SPEC, "baseline", self.root, IMAGE, "import json")

    def test_trial_success_removes_only_owned_server(self):
        result = self.run_trial()
        self.assertEqual(result["image_id"], IMAGE)
        self.assertEqual(result["tokens_s"], 42)
        self.assertGreaterEqual(result["gpu_seconds"], result["startup_s"])
        self.assertEqual(result["before"], result["after"])
        self.assertEqual(self.capture.call_args.args, ("docker", "rm", "-f", self.name))

    def test_cleanup_on_startup_and_benchmark_errors(self):
        for running, error in ((False, "exited during startup"), (True, "stream failed")):
            with self.subTest(running=running):
                with self.assertRaisesRegex(RuntimeError, error):
                    self.run_trial(running=running, client_fails=True)
                self.assertEqual(self.capture.call_args.args, ("docker", "rm", "-f", self.name))

    def test_cleanup_refuses_unknown_container(self):
        with self.assertRaisesRegex(RuntimeError, "could not confirm"):
            self.run_trial(label="")
        self.assertFalse(any(c.args[1] == "rm" for c in self.capture.call_args_list))


if __name__ == "__main__":
    unittest.main()
