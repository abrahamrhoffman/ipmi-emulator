"""Management operations shared by HTTPS and the SSH launcher."""

from pathlib import Path
import subprocess
import time

import httpx

NODES = {
    "node-arm-01": ("10.77.254.1", 9624, "/arm-key"),
    "node-x86-01": ("10.77.254.2", 9623, "/x86-key"),
}
PROVISION = ("enroll", "inspect", "provide", "deploy", "undeploy", "verify")
READ = {
    "events": ["sel", "elist"],
    "inventory": ["fru", "print"],
    "sensors": ["sdr", "list"],
    "bmc": ["mc", "info"],
    "boot": ["chassis", "bootparam", "get", "5"],
    "power": ["power", "status"],
}


def post(url, keyfile, body, timeout):
    key = Path(keyfile).read_text().strip()
    reply = httpx.post(
        url, headers={"Authorization": "Bearer " + key}, trust_env=False, json=body, timeout=timeout
    )
    response = reply.json()
    if reply.is_error:
        raise RuntimeError(response.get("error", f"Service returned {reply.status_code}"))
    return response


def worker(name, op="status", body=None):
    host, _, key = NODES[name]
    return post(f"http://{host}:9377/{op}", key, body or {}, 180 if op == "workload" else 3)


def ironic(name, verb="status"):
    data = post(
        f"http://127.0.0.1:9385/{verb}/{name}", "/ipmi/ironic", {}, 6 if verb == "status" else 4100
    )
    return data["nodes"] if name == "all" else data["nodes"][0]


def ipmi_command(name, *args):
    host, port, _ = NODES[name]
    return [
        "ipmitool",
        "-I",
        "lanplus",
        "-C",
        "3",
        "-H",
        host,
        "-p",
        str(port),
        "-U",
        "operator",
        "-f",
        "/ipmi/" + name,
        *args,
    ]


def ipmi(name, *args):
    result = subprocess.run(
        ipmi_command(name, *args), capture_output=True, text=True, errors="replace", timeout=30
    )
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "IPMI command failed").strip()[:800])
    return result.stdout.strip()


def snapshot():
    try:
        info = {node["name"]: node for node in ironic("all")}
    except Exception as e:
        info = {name: {"provision_state": "unknown", "last_error": str(e)} for name in NODES}
    result = []
    for name in NODES:
        try:
            node = dict(worker(name), online=True)
        except Exception as e:
            node = dict(node_name=name, online=False, error=str(e))
        node["ironic"] = info.get(name)
        result.append(node)
    return result


def check_idle(node):
    if node["provision_state"] in ("inspect failed", "verify failed", "deploy failed", "clean failed"):
        return
    if node.get("target_provision_state") or node["provision_state"] not in (
        "absent",
        "enroll",
        "manageable",
        "active",
        "available",
        "deploy failed",
        "verify failed",
        "inspect failed",
        "clean failed",
        "error",
    ):
        raise ValueError("Ironic is busy. Check the operation before retrying.")


def provision(name, verb):
    node = ironic(name)
    check_idle(node)
    if verb == "deploy" and node["provision_state"] != "active":
        node = ironic(name, "enroll")
        if node["provision_state"] in ("manageable", "inspect failed"):
            if node["provision_state"] == "inspect failed" or not node.get("inspection_finished_at"):
                ironic(name, "inspect")
            ironic(name, "provide")
    return ironic(name, verb)


def execute(name, op, data):
    if op in PROVISION:
        return provision(name, op)
    if op == "workloads":
        if data.get("op") not in ("guest", "selftest"):
            raise ValueError("Choose guest or selftest")
        return worker(name, "workload", data)
    if op == "faults":
        return worker(name, "fault", data)
    check_idle(ironic(name))
    if op == "power":
        action = data["action"]
        if action not in ("on", "off", "soft", "cycle", "reset"):
            raise ValueError("unknown power action")
        previous = worker(name)
        output = ipmi(name, "power", action)
        end = time.monotonic() + (120 if action == "soft" else 35)
        while time.monotonic() < end:
            time.sleep(0.5)
            current = worker(name)
            if current["power"] == (action not in ("off", "soft")):
                if action in ("cycle", "reset") and previous["started"] == current["started"]:
                    continue
                return {"message": output, "power": current["power"]}
            if current["error"]:
                raise RuntimeError(current["error"])
        raise TimeoutError("VM did not reach requested power state")
    if op == "boot":
        target = data["target"]
        if target not in ("pxe", "disk", "none"):
            raise ValueError("unknown boot target")
        if not isinstance(data.get("persistent", False), bool):
            raise ValueError("persistent must be a boolean")
        options = "options=efiboot" + (",persistent" if data.get("persistent") else "")
        ipmi(name, "chassis", "bootdev", target, options)
        result = worker(name)["boot"].split()
        if result[0] != target.upper() or (
            target != "none" and (result[1] == "PERSISTENT") != bool(data.get("persistent"))
        ):
            raise RuntimeError("Boot override did not match controller readback")
        return {"flags": ipmi(name, *READ["boot"])}
    raise ValueError("unknown operation")
