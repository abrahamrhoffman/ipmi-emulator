#!/usr/bin/env python3
"""Standalone Ironic API client for the two named, isolated laboratory guests."""
import argparse
import base64
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

ROOT = Path(os.getenv("LAB_ROOT", "/var/lib/ipmi-lab"))
SECRETS = Path("/run/secrets")
SUPPORT = Path("/opt/lab")
PUBLIC_KEY = Path("/run/guest/id_ed25519.pub")
HTTP = "http://10.77.0.1:8081"
API = "http://10.77.0.1:6385/v1"
NODES = {
    "node-arm-01": ("arm64", "aarch64", "52:54:00:77:00:11", "10.77.254.1", 9624),
    "node-x86-01": ("amd64", "x86_64", "52:54:00:77:00:12", "10.77.254.2", 9623),
}
VERBS = ("status", "prepare", "enroll", "inspect", "provide", "deploy", "verify", "undeploy")
FIELDS = ("name", "uuid", "provision_state", "target_provision_state", "power_state",
          "maintenance", "last_error", "inspection_finished_at", "provision_updated_at")


def secret(name):
    return (SECRETS / name).read_text().strip()


def safe(text):
    for name in ("ironic", *NODES):
        if (SECRETS / name).exists():
            text = text.replace(secret(name), "[redacted]")
    return text[:1000]


def api(method, path, body=None, *, optional=False):
    with requests.Session() as session:
        session.trust_env = False
        r = session.request(method, API + path, auth=("operator", secret("ironic")),
                            headers={"X-OpenStack-Ironic-API-Version": "1.90"},
                            json=body, timeout=90)
    if r.status_code == 404 and optional:
        return None
    if not r.ok:
        raise RuntimeError(f"{method} {path}: HTTP {r.status_code} {safe(r.text)}")
    return r.json() if r.content else {}


def status(name):
    node = api("GET", "/nodes/" + name, optional=True)
    if node is None:
        return {"name": name, "provision_state": "absent"}
    result = {field: node.get(field) for field in FIELDS}
    result["properties"] = {k: v for k, v in node.get("properties", {}).items()
                            if k in ("cpu_arch", "cpus", "memory_mb", "local_gb", "capabilities")}
    if result["last_error"]:
        result["last_error"] = safe(result["last_error"])
    return result


def guest_manifest(arch):
    packages = {}
    for row in (SUPPORT / "guest-tools.sha256").read_text().splitlines():
        digest, path = row.split()
        if Path(path).parent == Path(arch):
            packages[Path(path).name] = digest
    if len(packages) != 5:
        raise RuntimeError(f"Missing package manifest for {arch}")
    return {"arch": arch, "packages": packages}


def publish_file(src, dst):
    if not dst.exists() or not dst.samefile(src):
        tmp = dst.with_suffix(dst.suffix + f".{os.getpid()}.tmp")
        os.link(src, tmp)
        tmp.replace(dst)


def prepare(name):
    arch = NODES[name][0]
    publish = ROOT / "httpboot" / "images"
    publish.mkdir(exist_ok=True)
    image = f"debian-{arch}.qcow2"
    for filename in (f"ipa-{arch}.kernel", f"ipa-{arch}.initramfs", image):
        src = ROOT / "assets" / filename
        if not src.is_file() or src.stat().st_size < 1024**2:
            raise RuntimeError(f"Run the asset preparation script first. Missing {filename}")
        publish_file(src, publish / filename)
    packages = publish / "guest-tools" / arch
    packages.mkdir(parents=True, exist_ok=True)
    for filename, expected in guest_manifest(arch)["packages"].items():
        src = ROOT / "assets" / "guest-tools" / arch / filename
        if hashlib.sha256(src.read_bytes()).hexdigest() != expected:
            raise RuntimeError(f"Invalid guest package {filename}")
        publish_file(src, packages / filename)
    with (publish / image).open("rb") as stream:
        image_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"name": name, "image": HTTP + "/images/" + image, "sha256": image_hash}


def ramdisk_params(name):
    uart = "ttyAMA0" if NODES[name][0] == "arm64" else "ttyS0"
    # No NTP route exists in the private provisioning network.
    return f"console={uart},115200 systemd.mask=chrony-wait.service"


def configdrive(name):
    mac = NODES[name][2]
    guest = Path("/opt/ipmilab/accelerators")
    files = []
    for src, dest, perms in [
        ("guest.py", "/usr/local/bin/ipmilab-guest", "0755"),
        ("ipmilab-guest.service", "/etc/systemd/system/ipmilab-guest.service", "0644")
    ]:
        files.append({"path": dest, "permissions": perms, "encoding": "b64",
                      "content": base64.b64encode((guest / src).read_bytes()).decode()})
    files.append({"path": "/etc/modules-load.d/ipmilab.conf", "permissions": "0644",
                  "content": "ipmi_si\nipmi_devintf\n"})
    arch = NODES[name][0]
    installer = "/usr/local/lib/ipmilab/guest-tools.py"
    files.append({"path": installer, "permissions": "0644",
                  "content": (SUPPORT / "guest-tools.py").read_text()})
    user = {"hostname": name, "ssh_pwauth": False, "disable_root": True,
            "ssh_authorized_keys": [PUBLIC_KEY.read_text().strip()],
            "write_files": files, "runcmd": [["modprobe", "ipmi_si"],
                                             ["modprobe", "ipmi_devintf"],
                                             ["systemctl", "daemon-reload"],
                                             ["systemctl", "enable", "--now", "ipmilab-guest"],
                                             ["python3", installer, f"{HTTP}/images/guest-tools/{arch}",
                                              json.dumps(guest_manifest(arch))]]}
    return {"meta_data": {"hostname": name},
            "user_data": "#cloud-config\n" + json.dumps(user) + "\n",
            "network_data": {"links": [{"id": "pxe", "type": "phy", "ethernet_mac_address": mac}],
                             "networks": [{"id": "pxe-net", "type": "ipv4_dhcp", "link": "pxe"}],
                             "services": []}}


def transition(name, target, destination, **data):
    api("PUT", f"/nodes/{name}/states/provision", {"target": target, **data})
    end = time.monotonic() + 4000
    while time.monotonic() < end:
        node = status(name)
        state = node["provision_state"]
        if state == destination and not node["target_provision_state"]:
            return node
        if "fail" in state or state == "error" or node.get("maintenance"):
            raise RuntimeError(f"{name} {state}: {node.get('last_error')}")
        time.sleep(3)
    raise TimeoutError(f"{name} did not reach {destination}. Check Ironic status before retrying.")


def act(verb, name):
    if verb == "prepare":
        return prepare(name)
    path = "/nodes/" + name
    current = status(name)
    state = current["provision_state"]
    if verb == "status":
        return current
    if verb == "verify":
        if state != "active" or current.get("power_state") != "power on":
            raise RuntimeError("Expected active node with power on")
        observed = api("GET", path + "/inventory")["inventory"]
        if observed["cpu"]["architecture"] != NODES[name][1]:
            raise RuntimeError("Inspected CPU architecture differs from the node definition")
        if NODES[name][2] not in {i["mac_address"] for i in observed["interfaces"]}:
            raise RuntimeError("Inspected MAC differs from the node definition")
        if observed["boot"]["current_boot_mode"] != "uefi" or not observed["disks"]:
            raise RuntimeError("Inspection did not confirm UEFI and a local disk")
        current["inventory"] = {
            "architecture": observed["cpu"]["architecture"],
            "cpus": observed["cpu"]["count"],
            "memory_bytes": observed["memory"]["total"],
            "disk_bytes": [d["size"] for d in observed["disks"]],
            "mac": NODES[name][2], "boot_mode": "uefi",
        }
        return current
    if verb == "enroll":
        arch, cpu, mac, bmc, port = NODES[name]
        if state == "absent":
            prepare(name)
            api("POST", "/nodes", {
                "name": name, "driver": "ipmi", "resource_class": "baremetal",
                "driver_info": {"ipmi_address": bmc, "ipmi_port": port,
                                "ipmi_username": "operator", "ipmi_password": secret(name),
                                "ipmi_priv_level": "ADMINISTRATOR", "ipmi_cipher_suite": "3",
                                "kernel_append_params": ramdisk_params(name),
                                "deploy_kernel": f"{HTTP}/images/ipa-{arch}.kernel",
                                "deploy_ramdisk": f"{HTTP}/images/ipa-{arch}.initramfs"},
                "properties": {"cpu_arch": cpu, "capabilities": "boot_mode:uefi"},
            })
            current = status(name)
            state = current["provision_state"]
        ports = api("GET", "/ports?node_uuid=" + current["uuid"])["ports"]
        if not ports and state == "enroll":
            api("POST", "/ports", {"address": mac, "node_uuid": current["uuid"], "pxe_enabled": True})
        elif {p["address"] for p in ports} != {mac}:
            raise RuntimeError("Unexpected existing port configuration")
        if state in ("enroll", "verify failed"):
            return transition(name, "manage", "manageable")
        return current
    if (verb, state) in {("inspect", "manageable"), ("inspect", "inspect failed"),
                         ("provide", "manageable"), ("deploy", "available")}:
        current_params = api("GET", path)["driver_info"].get("kernel_append_params")
        if current_params != ramdisk_params(name):
            api("PATCH", path, [{"op": "add", "path": "/driver_info/kernel_append_params",
                                 "value": ramdisk_params(name)}])
    if verb == "inspect":
        if state in ("manageable", "inspect failed"):
            return transition(name, "inspect", "manageable")
    if verb == "provide":
        if state == "manageable":
            return transition(name, "provide", "available")
        if state in ("available", "active"):
            return current
    if verb == "deploy":
        if state == "active":
            return current
        if state == "available":
            release = prepare(name)
            drive = configdrive(name)
            info = {"image_source": release["image"], "image_os_hash_algo": "sha256",
                    "image_os_hash_value": release["sha256"], "image_disk_format": "qcow2",
                    "capabilities": {"boot_option": "local"}}
            api("PATCH", path, [{"op": "add", "path": "/instance_info", "value": info}])
            return transition(name, "active", "active", configdrive=drive)
    if verb == "undeploy":
        if state == "available":
            return current
        if state in ("active", "deploy failed"):
            return transition(name, "deleted", "available")
    raise RuntimeError(f"{verb} unsupported in state {state}")


class Busy(Exception):
    pass


def invoke(verb, target):
    if verb not in VERBS or target not in (*NODES, "all"):
        raise ValueError("Unknown action or node")
    result = []
    for name in NODES if target == "all" else [target]:
        with (ROOT / "locks" / (name + ".lock")).open("a") as lock:
            if verb != "status":
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise Busy(f"{name} has another operation in progress") from None
            result.append(act(verb, name))
    return {"ok": True, "nodes": result}


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, data):
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path != "/health":
            return self.reply(404, {"error": "unknown route"})
        try:
            ready = "ipmi" in {d["name"] for d in api("GET", "/drivers")["drivers"]}
        except Exception:
            ready = False
        self.reply(200 if ready else 503, {"ready": ready})

    def do_POST(self):
        if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + secret("ironic")):
            return self.reply(401, {"ok": False, "error": "unauthorized"})
        try:
            route = self.path.strip("/").split("/")
            if len(route) != 2:
                raise ValueError("Use /action/node")
            response = invoke(*route)
        except Exception as exc:
            code = 409 if isinstance(exc, Busy) else 400 if isinstance(exc, ValueError) else 502
            return self.reply(code, {"ok": False, "error": safe(str(exc))})
        self.reply(200, response)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("verb", choices=(*VERBS, "serve"))
    parser.add_argument("node", choices=(*NODES, "all"), nargs="?", default="all")
    args = parser.parse_args()
    if args.verb == "serve":
        ThreadingHTTPServer(("127.0.0.1", 9385), Handler).serve_forever()
    else:
        try:
            print(json.dumps(invoke(args.verb, args.node)))
        except Exception as exc:
            print(json.dumps({"ok": False, "error": safe(str(exc))}))
            sys.exit(1)
