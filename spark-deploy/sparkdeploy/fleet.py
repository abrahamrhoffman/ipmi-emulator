"""A narrow RPC surface over the lab's SSH inventory, or local Docker for CI."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
NODES = ("spark0", "spark1")
CONTEXT = {k: (HERE.parent / "service" / k).read_text() for k in ("main.go", "Dockerfile", "go.mod")}


def pack(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha(data):
    return hashlib.sha256(pack(data).encode()).hexdigest()


SERVICE = sha(CONTEXT)


def write(path, text):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def inventory(lab):
    if not (lab / "labctl").is_file():
        raise ValueError("Start in the IPMI checkout containing labctl, or set --lab-root")
    path = lab / ".lab-hosts"
    names = path.read_text().splitlines() if path.exists() else list(NODES)
    if (len(names) != 2 or len(set(names)) != 2 or
            not all(re.fullmatch(r"(?:[\w.][\w.-]*@)?[\w][\w.-]*", v) for v in names)):
        raise ValueError("expected two distinct SSH destinations in .lab-hosts")
    return dict(zip(NODES, names))


def lab_guard(lab):
    def query(name):
        p = subprocess.run([str(lab / "labctl"), name], cwd=lab, capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=90)
        if p.returncode:
            raise RuntimeError("check ./labctl " + name + " before deploying")
        return json.loads(p.stdout)
    nodes = query("status")
    if not isinstance(nodes, dict) or len(nodes) != 2:
        raise ValueError("expected two lab nodes")
    for n in nodes.values():
        ironic = n.get("ironic") or {}
        if n.get("online") is not True or ironic.get("maintenance") or ironic.get("target_provision_state"):
            raise RuntimeError("IPMI lab offline, in maintenance, or provisioning")
    jobs = query("jobs")
    if not isinstance(jobs, list) or any(j.get("state") not in
            ("completed", "succeeded", "success", "failed", "interrupted", "done", "error", "cancelled") for j in jobs):
        raise RuntimeError("IPMI job active or unknown job status")


def tool(args, stdin=""):
    p = subprocess.run(["ssh-keygen", *args], text=True, input=stdin,
                       capture_output=True, timeout=20)
    if p.returncode:
        raise RuntimeError("OpenSSH signing failed. Check ssh-keygen and the local signing key.")
    return p.stdout.strip()


class Fleet:
    def __init__(self, root, mode, lab):
        self.root, self.mode, self.lab = root, mode, lab
        self.hosts = inventory(lab) if mode == "live" else dict(zip(NODES, NODES))
        self.key = root / "controller"
        self.public = None

    def signer(self, *, create=False):
        if not self.key.exists():
            if not create or self.key.with_suffix(".pub").exists():
                raise RuntimeError("missing local deployment signing key")
            tool(["-q", "-t", "ed25519", "-N", "", "-C", "sparkdeploy", "-f", str(self.key)])
        if self.key.is_symlink() or self.key.stat().st_mode & 0o077:
            raise RuntimeError("use a private local signing key with mode 0600")
        self.public = " ".join(tool(["-y", "-P", "", "-f", str(self.key)]).split()[:2])
        return sha(self.public)

    def rpc(self, node, op, **data):
        msg = dict(op=op, node=node, ci=self.mode == "docker", **data)
        if op != "doctor":
            msg.update(public_key=self.public, service_sha=SERVICE)
        if op == "bootstrap":
            msg["files"] = CONTEXT
        if op == "apply":
            payload = pack(dict(data, node=node, service_sha=SERVICE))
            for k in data:
                del msg[k]
            msg["payload"] = payload
            msg["signature"] = tool(["-Y", "sign", "-n", "sparkdeploy", "-f", str(self.key), "-"], payload) + "\n"
        code = (HERE / "worker.py").read_text()
        cmd = ["python3", "-I", "-B", "-c", "import sys,json; exec(json.loads(sys.stdin.readline()))"]
        if self.mode == "live":
            cmd = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                   "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=20", "-o",
                   "ServerAliveCountMax=3", self.hosts[node], shlex.join(cmd)]
        else:
            cmd[0] = sys.executable
        process = subprocess.run(cmd, text=True, input=pack(code)+"\n"+pack(msg)+"\n",
                                 capture_output=True, timeout=900 if op == "bootstrap" else 90)
        if not process.stdout:
            raise RuntimeError(f"{node} {op} failed. Check host access, Python and Docker.")
        obj = json.loads(process.stdout)
        if not isinstance(obj, dict) or "error" in obj or process.returncode:
            reason = str(obj.get("error", "worker failure"))[:420] if isinstance(obj, dict) else "bad response"
            raise RuntimeError(f"{node} {op}: {reason}")
        return obj

    def doctor(self):
        if self.mode == "live":
            lab_guard(self.lab)
        with ThreadPoolExecutor(max_workers=2) as pool:
            samples = list(pool.map(lambda h: self.rpc(h, "doctor"), NODES))
        identities = {h: v["machine"] for h, v in zip(NODES, samples)}
        if not all(identities.values()) or (self.mode == "live" and len(set(identities.values())) != 2):
            raise RuntimeError("the inventory must refer to two distinct physical hosts")
        return identities

    def guard(self):
        if self.mode == "live":
            lab_guard(self.lab)

    def confirm_target(self, node, machine):
        if self.rpc(node, "doctor")["machine"] != machine:
            raise RuntimeError("host identity changed")


class Demo:
    """Deterministic synthetic targets with restartable state, never using SSH."""
    def __init__(self, root, *_):
        self.root = root

    def signer(self, **kwargs):
        return "simulated"

    def doctor(self):
        return {h: h for h in NODES}

    def guard(self):
        pass

    def confirm_target(self, node, machine):
        if node != machine:
            raise RuntimeError("simulated identity changed")

    def rpc(self, node, op, **data):
        path = self.root / (node + ".json")
        item = json.loads(path.read_text()) if path.exists() else dict(config=None, revision="empty", sequence=0)
        if op == "apply":
            if data["expected"] != item["revision"] or data["sequence"] <= item["sequence"]:
                raise RuntimeError("stale change")
            item = {k: data[k] for k in ("revision", "config", "sequence")}
            write(path, pack(item))
        if op == "probe":
            cfg = item["config"]
            n = cfg["percent"]
            return dict(revision=item["revision"], requests=100, exposed=n, mismatches=0,
                        errors=(n+4)//5 if cfg["fault_pct"] else 0,
                        p95_ms=round(1.2 + n/100 + (0.5 if node == "spark1" else 0), 2))
        if op == "remove":
            path.unlink(missing_ok=True)
            return {"removed": True}
        return item
