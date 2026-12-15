"""Run with PYTHONPATH=src inside the worker image. No real disks or VMs."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from lab import worker as w


class WorkerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        fixtures = patch.multiple(w, ROOT=root, SENSORS=root, DISK=root / "test.qcow2")
        fixtures.start()
        self.addCleanup(fixtures.stop)
        self.vm = w.Machine()

    def test_control(self):
        self.assertEqual(self.vm.control("GET POWER"), "OK 0")
        for op in ("RESET", "SOFT", "ON", "OFF", "CYCLE"):
            self.assertEqual(self.vm.control("SET POWER " + op), "OK")
            self.assertEqual(self.vm.actions.get(), op)
        for line in ("SET POWER", "SET POWER BAD", "SET BOOT PXE ONCE", "SET BOOT USB PERSISTENT UEFI"):
            with self.assertRaises(ValueError):
                self.vm.control(line)

    def test_override_consumption_and_clear(self):
        self.vm.control("SET BOOT PXE PERSISTENT UEFI")
        self.vm.control("SET BOOT DISK ONCE UEFI")
        vm = w.Machine()
        vm.started("DISK ONCE UEFI", "DISK")
        self.assertEqual(w.Machine().control("GET BOOT"), "OK PXE PERSISTENT UEFI")
        vm.control("SET BOOT NONE ONCE UEFI")
        self.assertEqual(w.Machine().control("GET BOOT"), "OK NONE ONCE UEFI")
        self.assertEqual(vm.state["default"], "DISK")
        vm.change(error="previous failure")
        vm.control("SET POWER ON")
        self.assertEqual(vm.state["error"], "")

    def test_failed_start_retains_override(self):
        self.vm.control("SET BOOT DISK PERSISTENT UEFI")
        self.vm.control("SET BOOT PXE ONCE UEFI")
        with (
            patch.object(w, "host_memory", return_value={"MemAvailable": 100}),
            patch.dict(os.environ, MEMORY_MIB="16384"),
        ):
            with self.assertRaisesRegex(RuntimeError, "memory"):
                self.vm.launch()
        recovered = w.Machine()
        self.assertEqual(recovered.control("GET BOOT"), "OK PXE ONCE UEFI")
        self.assertEqual(recovered.state["default"], "DISK")

    def test_faults(self):
        with patch.object(w.Machine, "status", return_value={}):
            self.vm.call("fault", {"name": "gpu-unavailable"})
            self.vm.call("fault", {"name": "fan-failure"})
            self.assertEqual((w.SENSORS / "fan").read_text().strip(), "0")
            self.assertEqual((w.SENSORS / "gpu_fault").read_text().strip(), "1")
            self.assertEqual(len(w.Machine().state["faults"]), 2)
            self.vm.call("fault", {"name": "clear"})
            self.assertEqual((w.SENSORS / "gpu_fault").read_text().strip(), "0")
            self.assertEqual(self.vm.sensors["gpu"], 35)
            with self.assertRaises(ValueError):
                self.vm.call("fault", {"name": "other"})

    def test_both_firmwares(self):
        for arch in ("x86_64", "aarch64"):
            env = dict(
                ARCH=arch,
                NODE_NAME="node",
                IPMI_GUID="test",
                VCPUS="2",
                MEMORY_MIB="4096",
                MAC="52:54:00:77:00:11",
            )
            for order in ("PXE", "DISK"):
                args = w.command_line(env, order, "CODE.fd", "VARS.fd")
                self.assertEqual("-kernel" in args, arch == "aarch64" and order == "PXE")
                self.assertNotIn("-boot", args)
                self.assertIn("ipmi-bmc-extern", str(args))
                self.assertIn("pci-ipmi-kcs" if arch == "aarch64" else "isa-ipmi-kcs", str(args))
                first = next(a for a in args if a.endswith("bootindex=1"))
                self.assertTrue(first.startswith("virtio-net" if order == "PXE" else "virtio-blk"))

    def test_console_log_redaction(self):
        with patch.object(w, "tail", return_value="ipa-agent-token=private password=test123 vda"):
            result = self.vm.call("console", {})
            self.assertNotIn("private", result["log"])
            self.assertNotIn("test123", result["log"])
            self.assertIn("vda", result["log"])


if __name__ == "__main__":
    unittest.main()
