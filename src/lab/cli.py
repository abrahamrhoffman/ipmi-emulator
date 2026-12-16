"""Authenticated CLI for the lab HTTPS API. Invoked inside the web service."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import ssl
import sys
import time

import httpx

from .controller import NODES, PROVISION, READ


BACKENDS = {
    "kcs": "linux-ipmi",
    "graphics": "virtio-gpu-drm",
    "gpu-add": "pallas-gpu-cpu",
    "gpu-matmul": "pallas-gpu-cpu",
    "tpu-matmul": "pallas-tpu-cpu",
}
EXPECTED_SENSORS = (
    "Board Temp",
    "System Fan",
    "PSU Voltage",
    "CPU Temp",
    "GPU Temp",
    "TPU Temp",
    "Memory Health",
    "Disk Health",
)
ROOT = "https://127.0.0.1:8443/api/v1/"


def arguments(argv):
    parser = argparse.ArgumentParser(prog="./labctl")
    commands = parser.add_subparsers(dest="command", required=True)
    for cmd in ("hosts", "jobs", "readiness"):
        commands.add_parser(cmd)
    for cmd in ("status", "test", *PROVISION, *READ, "history", "workload", "fault"):
        sub = commands.add_parser(cmd)
        if cmd == "status":
            sub.add_argument("node", choices=(*NODES, "all"), nargs="?", default="all")
        else:
            sub.add_argument(
                "node", choices=NODES if cmd in ("undeploy", "fault", "workload") else (*NODES, "all")
            )
        if cmd == "workload":
            sub.add_argument("device", choices=BACKENDS)
            sub.add_argument("--compare-cuda", action="store_true")
            sub.add_argument("--selftest", action="store_true", help="Run without a guest")
            sub.add_argument("--seed", type=int, default=1)
        elif cmd == "power":
            sub.add_argument(
                "action", nargs="?", choices=("status", "on", "off", "reset", "cycle", "soft")
            )
        elif cmd == "boot":
            sub.add_argument("target", nargs="?", choices=("status", "disk", "pxe", "none"))
            sub.add_argument("--persistent", action="store_true")
        elif cmd == "fault":
            sub.add_argument("fault")
        elif cmd == "undeploy":
            sub.add_argument("--confirm", required=True, metavar="NODE")
    args = parser.parse_args(argv)
    if args.command == "undeploy" and args.confirm != args.node:
        parser.error("--confirm must match the node being undeployed")
    if args.command == "workload":
        if args.compare_cuda and not args.device.startswith("gpu-"):
            parser.error("--compare-cuda requires gpu-add or gpu-matmul")
        if args.selftest and args.device in ("kcs", "graphics"):
            parser.error("KCS and graphics require a running guest")
        if not 0 <= args.seed <= 255:
            parser.error("--seed must be in 0..255")
    if args.command == "boot" and args.persistent and args.target not in ("pxe", "disk"):
        parser.error("--persistent requires pxe or disk")
    return args


def api(client, path, body=None):
    response = client.get(path) if body is None else client.post(path, json=body)
    if not response.is_success:
        try:
            detail = response.json().get("detail", response.reason_phrase)
        except ValueError:
            detail = response.reason_phrase
        raise RuntimeError(f"HTTP {response.status_code} {path}: {detail}")
    return response.json()


def submit(client, name, op, body):
    ident = api(client, f"nodes/{name}/{op}", body)["id"]
    print(f"{name}  {op}  job {ident}", file=sys.stderr, flush=True)
    # Deployment can include enrollment, inspection, cleaning and deployment,
    # each with a separate Ironic timeout. Never retry a POST after a timeout.
    deadline = time.monotonic() + (18000 if op in PROVISION else 240)
    while time.monotonic() < deadline:
        job = api(client, f"jobs/{ident}")
        if job["state"] == "done":
            return json.loads(job["result"])
        if job["state"] != "running":
            raise RuntimeError(f"{name} {op} {job['state']}: {job['result']}")
        time.sleep(3 if op in PROVISION else 0.5)
    raise RuntimeError(f"Timed out waiting for job {ident}. Check ./labctl jobs before retrying.")


def identity(text):
    values = {}
    for label, key in (
        ("Device ID", "device_id"),
        ("Product ID", "product_id"),
        ("Manufacturer ID", "manufacturer_id"),
        ("IPMI Version", "ipmi_version"),
    ):
        match = re.search(rf"^{label}\s*:\s*([\d.]+)", text, re.MULTILINE)
        if not match:
            raise RuntimeError(f"Missing {label} in mc info")
        values[key] = match[1] if key == "ipmi_version" else int(match[1])
    return values


def verify_guest(client, node):
    """Cross-check Ironic, live LAN+ reads, and the in-guest workload agent."""
    name = node["node_name"]
    # Ironic can report active several minutes before cloud-init starts the guest service.
    deadline = time.monotonic() + 300
    while True:
        ironic = node.get("ironic") or {}
        if (
            not node["online"]
            or not node.get("power")
            or ironic.get("provision_state") != "active"
            or ironic.get("maintenance")
        ):
            raise RuntimeError(f"{name} must be online, active, powered on and out of maintenance")
        channels = (node.get("accelerator") or {}).get("guest", {})
        if ironic.get("power_state") == "power on" and channels.get("gpu") and channels.get("tpu"):
            break
        if time.monotonic() >= deadline:
            raise RuntimeError(f"{name} timed out waiting for Ironic power sync or guest channels")
        time.sleep(3)
        node = next(n for n in api(client, "nodes?fresh=true") if n["node_name"] == name)

    def read(view):
        return api(client, f"nodes/{name}/{view}")["text"]

    device = identity(read("bmc"))
    if device["ipmi_version"] != "2.0" or name not in read("inventory"):
        raise RuntimeError(f"{name} returned unexpected BMC identity or FRU")
    if "Chassis Power is on" not in read("power") or "Boot parameter" not in read("boot"):
        raise RuntimeError(f"{name} returned unexpected chassis state")
    sensors = read("sensors")
    missing = [sensor for sensor in EXPECTED_SENSORS if sensor not in sensors]
    if missing or "no reading" in sensors.lower():
        raise RuntimeError(f"{name} missing or unreadable sensors: {missing or sensors}")
    read("events")  # An empty SEL is valid.
    accelerator = node.get("accelerator") or {}
    cuda = accelerator.get("cuda") is True
    verified = {}
    for kind, backend in BACKENDS.items():
        compare = cuda and kind.startswith("gpu-")
        result = submit(
            client,
            name,
            "workloads",
            {
                "device": kind,
                "op": "guest",
                "seed": 1,
                "compare_cuda": compare,
            },
        )
        digest = result.get("result_sha256", "")
        if (
            not result.get("ok")
            or result.get("guest_verified") is not True
            or result.get("guest_arch") != node["arch"]
            or result.get("device") != kind
            or result.get("backend") != backend
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
        ):
            raise RuntimeError(f"{name} failed {kind} guest verification")
        if kind == "kcs" and any(result.get(key) != val for key, val in device.items()):
            raise RuntimeError(f"{name} guest KCS identity differs from LAN+")
        if compare and result.get("cuda", {}).get("result_sha256") != digest:
            raise RuntimeError(f"{name} CUDA comparison failed for {kind}")
        verified[kind] = digest
    if verified["gpu-matmul"] != verified["tpu-matmul"]:
        raise RuntimeError(f"{name} GPU and TPU matrix results differ")
    return {"ok": True, "arch": node["arch"], "lanplus": device, "guest": verified, "cuda": cuda}


def execute(client, args):
    op = args.command
    if op in ("hosts", "jobs", "readiness"):
        return api(client, op)
    names = tuple(NODES) if args.node == "all" else (args.node,)
    if op in ("status", "test"):
        nodes = {n["node_name"]: n for n in api(client, "nodes?fresh=true")}
        if op == "status":
            return {name: nodes[name] for name in names}

    def single(name):
        if op == "test":
            return verify_guest(client, nodes[name])
        if op == "workload":
            return submit(
                client,
                name,
                "workloads",
                {
                    "device": args.device,
                    "seed": args.seed,
                    "compare_cuda": args.compare_cuda,
                    "op": "selftest" if args.selftest else "guest",
                },
            )
        if op == "fault":
            return submit(client, name, "faults", {"name": args.fault})
        if op == "power" and args.action not in (None, "status"):
            result = submit(client, name, op, {"action": args.action})
            live = api(client, f"nodes/{name}/power")["text"].strip()
            expected = args.action not in ("off", "soft")
            state = "on" if expected else "off"
            if result.get("power") is not expected or live != f"Chassis Power is {state}":
                raise RuntimeError(f"{name} expected power {state} after {args.action}, got {live}")
            return dict(result, text=live)
        if op == "boot" and args.target not in (None, "status"):
            return submit(client, name, op, {"target": args.target, "persistent": args.persistent})
        if op in PROVISION:
            return submit(client, name, op, {"confirm": args.confirm} if op == "undeploy" else {})
        return api(client, f"nodes/{name}/{op}")

    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        jobs = {name: pool.submit(single, name) for name in names}
        results = {}
        errors = {}
        for name, job in jobs.items():
            try:
                results[name] = job.result()
            except (RuntimeError, httpx.HTTPError, KeyError, ValueError) as exc:
                errors[name] = str(exc)
    if errors:
        raise RuntimeError(json.dumps({"completed": results, "errors": errors}, indent=2))
    return results


def main():
    args = arguments(sys.argv[1:])
    try:
        context = ssl.create_default_context(cafile="/ca.crt")
        password = Path("/auth/admin").read_text().strip()
        with httpx.Client(
            base_url=ROOT,
            verify=context,
            auth=("admin", password),
            headers={"X-Lab": "1"},
            trust_env=False,
            timeout=45,
        ) as client:
            print(json.dumps(execute(client, args), indent=2))
    except (OSError, RuntimeError, httpx.HTTPError, ValueError, KeyError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
