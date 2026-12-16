"""Run inside the web image with PYTHONPATH=src python3 -m unittest discover -s tests."""
import contextlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import httpx

from lab import cli


ARM, X86 = tuple(cli.NODES)


def node(name):
    return {
        "node_name": name, "online": True, "power": True,
        "arch": "aarch64" if name == ARM else "x86_64",
        "ironic": {"provision_state": "active", "power_state": "power on"},
        "accelerator": {"cuda": name == ARM, "guest": {"gpu": True, "tpu": True}},
    }


class Controller:
    """Small HTTP fixture that checks direct BMC reads and decodes job bodies."""

    def __init__(self):
        self.nodes = [node(ARM), node(X86)]
        self.requests = []
        self.jobs = {}
        self.fail = False
        self.bad_kcs = False
        self.power = {ARM: True, X86: True}
        self.lag = False

    def __call__(self, req):
        self.requests.append(req)
        assert str(req.url).startswith(cli.ROOT)
        path = req.url.path.removeprefix("/api/v1/")
        if path == "nodes":
            assert req.url.params["fresh"] == "true"
            return httpx.Response(200, json=self.nodes)
        if path in ("hosts", "jobs"):
            return httpx.Response(200, json=[])
        if path == "readiness":
            return httpx.Response(200, json={"ready": False, "blockers": ["Lab jobs unavailable"]})
        if path.startswith("jobs/"):
            if self.fail:
                return httpx.Response(200, json={"state": "failed", "result": "Unavailable"})
            result = self.jobs[path.split("/")[-1]]
            return httpx.Response(200, json={"state": "done", "result": json.dumps(result)})
        _, name, action = path.split("/")
        if req.method == "GET":
            data = {
                "bmc": "Device ID : 0\nManufacturer ID : 0\nProduct ID : 1 (0x0001)\nIPMI Version : 2.0",
                "power": "Chassis Power is " + ("on" if self.power[name] else "off"),
                "inventory": f"Product Name: {name}",
                "boot": "Boot parameter version: 1", "events": "",
                "sensors": "\n".join(cli.EXPECTED_SENSORS),
            }
            return httpx.Response(200, json={"text": data[action]})
        body = json.loads(req.content)
        ident = f"{name}-{action}-{body.get('device', 'default')}"
        if action == "workloads":
            kind = body["device"]
            result = {
                "device": kind, "backend": cli.BACKENDS[kind], "ok": True,
                "guest_arch": node(name)["arch"], "guest_verified": True, "result_sha256": "a" * 64,
            }
            if kind == "kcs":
                result.update(device_id=int(self.bad_kcs), manufacturer_id=0, product_id=1,
                              ipmi_version="2.0")
            if body["compare_cuda"]:
                result["cuda"] = {"result_sha256": result["result_sha256"]}
        else:
            result = {"action": action, "name": name, "body": body}
            if action == "power":
                result["power"] = body["action"] not in ("off", "soft")
                if not self.lag:
                    self.power[name] = result["power"]
        self.jobs[ident] = result
        return httpx.Response(202, json={"id": ident})


class TestCli(unittest.TestCase):
    def setUp(self):
        self.api = Controller()
        self.client = httpx.Client(base_url=cli.ROOT, transport=httpx.MockTransport(self.api))
        self.addCleanup(self.client.close)

    def command(self, *words):
        with contextlib.redirect_stderr(io.StringIO()):
            return cli.execute(self.client, cli.arguments(words))

    def test_nondestructive_integration(self):
        report = self.command("test", "all")
        self.assertTrue(all(row["ok"] for row in report.values()))
        writes = [r for r in self.api.requests if r.method == "POST"]
        self.assertEqual(len(writes), 2 * len(cli.BACKENDS))
        for req in writes:
            self.assertTrue(req.url.path.endswith("/workloads"))
            body = json.loads(req.content)
            self.assertEqual(body["op"], "guest")
            self.assertEqual(body["compare_cuda"], ARM in req.url.path and body["device"].startswith("gpu-"))

    def test_inactive_node_blocks_workloads(self):
        self.api.nodes[0]["ironic"]["provision_state"] = "available"
        with self.assertRaisesRegex(RuntimeError, "active"):
            self.command("test", ARM)
        self.assertFalse(self.api.jobs)

    def test_wait_for_guest_before_submitting(self):
        channels = self.api.nodes[0]["accelerator"]["guest"]
        channels["gpu"] = False
        def ready(_):
            self.assertFalse(self.api.jobs)
            channels["gpu"] = True
        with patch.object(cli.time, "sleep", side_effect=ready) as delay:
            self.assertTrue(self.command("test", ARM)[ARM]["ok"])
            delay.assert_called_once()

    def test_kcs_must_match_live_lan(self):
        self.api.bad_kcs = True
        with self.assertRaisesRegex(RuntimeError, "KCS identity"):
            self.command("test", X86)

    def test_undeploy_requires_exact_confirmation(self):
        for args in (("undeploy", ARM), ("undeploy", ARM, "--confirm", X86),
                     ("undeploy", "all", "--confirm", "all"),
                     ("workload", ARM, "tpu-matmul", "--compare-cuda"),
                     ("boot", ARM, "--persistent")):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.command(*args)
        self.assertFalse(self.api.requests)

    def test_app_verbs(self):
        self.assertEqual(set(self.command("status")), {ARM, X86})
        self.assertEqual(self.command("hosts"), [])
        self.assertEqual(set(self.command("deploy", "all")), {ARM, X86})
        self.assertEqual(self.command("fault", ARM, "clear")[ARM]["body"], {"name": "clear"})
        self.assertEqual(self.command("power", X86, "reset")[X86]["body"], {"action": "reset"})
        self.assertEqual(self.command("boot", ARM, "pxe", "--persistent")[ARM]["body"],
                         {"target": "pxe", "persistent": True})

    def test_readiness_forwards_the_verdict_without_submitting_a_job(self):
        self.assertEqual(self.command("readiness"),
                         {"ready": False, "blockers": ["Lab jobs unavailable"]})
        self.assertEqual([(r.method, r.url.path) for r in self.api.requests],
                         [("GET", "/api/v1/readiness")])
        with self.assertRaises(SystemExit):
            self.command("readiness", "all")

    def test_failed_job_is_not_retried(self):
        self.api.fail = True
        with self.assertRaisesRegex(RuntimeError, "Unavailable"):
            self.command("deploy", X86)
        self.assertEqual(sum(r.method == "POST" for r in self.api.requests), 1)

    def test_power_reads_and_writes_check_live_bmc(self):
        for act in ("off", "on", "soft", "on", "reset", "cycle"):
            expected = "off" if act in ("off", "soft") else "on"
            output = self.command("power", ARM, act)[ARM]
            self.assertEqual(output["text"], "Chassis Power is " + expected)
            self.assertEqual(self.command("power", ARM)[ARM]["text"], output["text"])
            self.assertEqual(self.command("power", ARM, "status")[ARM]["text"], output["text"])
        self.assertFalse(any("/nodes?" in str(r.url) for r in self.api.requests))

    def test_power_disagreement_fails_without_replaying_action(self):
        self.api.lag = True
        with self.assertRaisesRegex(RuntimeError, "expected power off"):
            self.command("power", X86, "soft")
        self.assertEqual(sum(r.method == "POST" for r in self.api.requests), 1)

    def test_tls_credentials_and_no_proxy(self):
        with patch.object(cli.sys, "argv", ["./labctl", "hosts"]), \
                patch.object(Path, "read_text", return_value="fixture\n"), \
                patch.object(cli.ssl, "create_default_context") as tls, \
                patch.object(cli.httpx, "Client", return_value=self.client) as create, \
                contextlib.redirect_stdout(io.StringIO()):
            cli.main()
        tls.assert_called_once_with(cafile="/ca.crt")
        create.assert_called_once_with(base_url="https://127.0.0.1:8443/api/v1/",
                                       auth=("admin", "fixture"), headers={"X-Lab": "1"},
                                       trust_env=False, verify=tls.return_value, timeout=45)


if __name__ == "__main__":
    unittest.main()
