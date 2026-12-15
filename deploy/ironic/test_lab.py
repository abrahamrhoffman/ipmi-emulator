"""Offline tests for the restricted controller and the deployment payload."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lab = load("lab-ironic")
assets = load("fetch-assets")
tools = load("guest-tools")


class IronicTests(unittest.TestCase):
    def test_allowlist_precedes_files_and_api(self):
        for verb, target in (("delete", "all"), ("enroll", ".."), ("serve", "all")):
            with self.assertRaises(ValueError):
                lab.invoke(verb, target)

    def test_active_deploy_is_nondestructive(self):
        node = {"provision_state": "active"}
        with patch.object(lab, "status", return_value=node), patch.object(lab, "api") as api:
            self.assertEqual(lab.act("deploy", "node-arm-01"), node)
            api.assert_not_called()

    def test_enrollment_for_each_architecture(self):
        for name, (arch, cpu, mac, addr, port) in lab.NODES.items():
            calls = []

            def api(method, path, data=None):
                calls.append((method, path, data))
                if path.startswith("/ports?"):
                    return {"ports": []}

            with patch.object(lab, "status", side_effect=[
                 {"provision_state": "absent"}, {"provision_state": "enroll", "uuid": "id"}]), \
                 patch.object(lab, "api", api), patch.object(lab, "prepare"), \
                 patch.object(lab, "secret", return_value="dummy"), patch.object(lab, "transition") as transition:
                lab.act("enroll", name)
                node = calls[0][2]
                self.assertEqual(node["properties"]["cpu_arch"], cpu)
                info = node["driver_info"]
                self.assertEqual((info["ipmi_address"], info["ipmi_port"]), (addr, port))
                self.assertTrue(info["deploy_kernel"].endswith(f"{arch}.kernel"))
                self.assertTrue(info["deploy_ramdisk"].endswith(f"{arch}.initramfs"))
                self.assertIn("systemd.mask=chrony-wait.service", info["kernel_append_params"])
                self.assertEqual(calls[2][2]["address"], mac)
                transition.assert_called_once_with(name, "manage", "manageable")

    def test_configdrive_contains_guest_service_and_public_key_only(self):
        with patch.object(lab, "PUBLIC_KEY") as key, patch.object(lab, "SUPPORT", HERE), \
             patch.object(Path, "read_bytes", return_value=b"test"):
            key.read_text.return_value = "ssh-ed25519 test"
            node = "node-x86-01"
            config = lab.configdrive(node)
            user = json.loads(config["user_data"].splitlines()[1])
            self.assertEqual(user["ssh_authorized_keys"], ["ssh-ed25519 test"])
            self.assertFalse(user["ssh_pwauth"])
            self.assertEqual(config["network_data"]["links"][0]["ethernet_mac_address"], lab.NODES[node][2])
            self.assertEqual(user["runcmd"][-2], ["systemctl", "enable", "--now", "ipmilab-guest"])
            manifest = json.loads(user["runcmd"][-1][-1])
            self.assertEqual(manifest["arch"], "amd64")
            self.assertEqual(len(manifest["packages"]), 5)
            self.assertEqual(user["write_files"][0]["permissions"], "0755")

    def test_inspection_failure_is_reported(self):
        with patch.object(lab, "status", return_value={"provision_state": "inspect failed", "last_error": "timeout"}), \
             patch.object(lab, "api"):
            with self.assertRaisesRegex(RuntimeError, "timeout"):
                lab.transition("node-arm-01", "inspect", "manageable")

    def test_corrupt_cached_asset_rejected(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            (root / "ipa-amd64.kernel").write_bytes(b"broken")
            with self.assertRaisesRegex(RuntimeError, "release lock"):
                assets.fetch(root, ["ipa-amd64.kernel"])

    def test_package_lock_includes_both_architectures(self):
        with patch.object(lab, "SUPPORT", HERE):
            for arch in ("arm64", "amd64"):
                packages = lab.guest_manifest(arch)["packages"]
                for filename, digest in packages.items():
                    self.assertTrue(filename.endswith((f"_{arch}.deb", "_all.deb")))
                    self.assertEqual(assets.FILES[f"guest-tools/{arch}/{filename}"][1], digest)

    def test_wrong_package_hash_blocks_install(self):
        with patch.object(tools.subprocess, "check_output", return_value="arm64"), \
             patch.object(tools.urllib.request, "build_opener") as opener, \
             patch.object(tools.subprocess, "run") as dpkg:
            opener.return_value.open.return_value = io.BytesIO(b"corrupt payload")
            lock = {"arch": "arm64", "packages": {"ipmitool.deb": "0" * 64}}
            with self.assertRaisesRegex(RuntimeError, "Checksum mismatch"):
                tools.install("http://localhost:8081", lock)
            dpkg.assert_not_called()

    def test_publish_packages_and_images_idempotently(self):
        with tempfile.TemporaryDirectory() as path, patch.object(lab, "ROOT", Path(path)):
            source = Path(path) / "assets"
            (Path(path) / "httpboot").mkdir()
            tools = source / "guest-tools" / "arm64"
            tools.mkdir(parents=True)
            payload = b"verified-deb"
            (tools / "test.deb").write_bytes(payload)
            for filename in ("debian-arm64.qcow2", "ipa-arm64.kernel", "ipa-arm64.initramfs"):
                with (source / filename).open("wb") as image:
                    image.truncate(1024**2)
            lock = {"packages": {"test.deb": hashlib.sha256(payload).hexdigest()}}
            with patch.object(lab, "guest_manifest", return_value=lock):
                first = lab.prepare("node-arm-01")
                self.assertEqual(first, lab.prepare("node-arm-01"))
                self.assertEqual(first["image"], lab.HTTP + "/images/debian-arm64.qcow2")
                linked = Path(path) / "httpboot/images/guest-tools/arm64/test.deb"
                self.assertTrue(linked.samefile(tools / "test.deb"))
                (tools / "test.deb").write_bytes(b"corrupt")
                with self.assertRaisesRegex(RuntimeError, "Invalid guest package"):
                    lab.prepare("node-arm-01")

    def test_per_node_lock_rejects_concurrent_updates(self):
        with tempfile.TemporaryDirectory() as path, patch.object(lab, "ROOT", Path(path)):
            lock = Path(path) / "locks" / "node-arm-01.lock"
            lock.parent.mkdir()
            with lock.open("a") as handle:
                lab.fcntl.flock(handle, lab.fcntl.LOCK_EX)
                with self.assertRaises(lab.Busy):
                    lab.invoke("deploy", "node-arm-01")
                with patch.object(lab, "status", return_value={"name": "node-arm-01", "provision_state": "active"}):
                    self.assertTrue(lab.invoke("status", "node-arm-01")["ok"])

    def test_inventory_rejects_architecture_mismatch(self):
        with patch.object(lab, "status", return_value={"provision_state": "active", "power_state": "power on"}), \
             patch.object(lab, "api", return_value={"inventory": {"cpu": {"architecture": "aarch64"}}}):
            with self.assertRaisesRegex(RuntimeError, "architecture"):
                lab.act("verify", "node-x86-01")


if __name__ == "__main__":
    unittest.main()
