"""Two persistent SSH sessions using the IPMI lab's existing host inventory."""
import json
import os
import re
import select
import shlex
import subprocess
import time
from pathlib import Path

HOSTS = ("spark0", "spark1")
HERE = Path(__file__).resolve().parent
SSH = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12",
       "-o", "StrictHostKeyChecking=yes", "-o", "ServerAliveInterval=30",
       "-o", "ServerAliveCountMax=3"]


def targets(lab):
    path = lab / ".lab-hosts"
    values = path.read_text().splitlines() if path.is_file() else list(HOSTS)
    if (len(set(values)) != 2 or len(values) != 2 or
            not all(re.fullmatch(r"(?:[\w.][\w.-]*@)?[\w][\w.-]*", v) for v in values)):
        raise ValueError("expected two distinct SSH destinations in .lab-hosts")
    return dict(zip(HOSTS, values))


def lab_check(lab, verify):
    """Request non-mutating IPMI checks. Keep potentially sensitive output local."""
    ctl = lab / "labctl"
    if not ctl.is_file():
        if verify:
            raise RuntimeError("--verify-lab needs a checkout containing labctl")
        return []
    commands = [["status"], ["jobs"]]
    if verify:
        commands.append(["test", "all"])
    done = []
    for args in commands:
        label = "labctl " + " ".join(args)
        proc = subprocess.run([str(ctl), *args], cwd=lab, timeout=420,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL)
        if proc.returncode:
            raise RuntimeError(f"{label} failed; inspect it in your lab checkout before continuing")
        if args[0] == "jobs":
            jobs = json.loads(proc.stdout)
            if not isinstance(jobs, list) or not all(isinstance(j, dict) and "state" in j for j in jobs):
                raise RuntimeError("unrecognized lab job list")
            if any(j["state"] in ("running", "queued", "pending") for j in jobs):
                raise RuntimeError("an IPMI lab job is active; wait for it to finish")
        if args[0] == "status":
            status = json.loads(proc.stdout)
            if not isinstance(status, dict) or len(status) != 2:
                raise RuntimeError("expected two IPMI lab nodes")
            for node in status.values():
                if not isinstance(node, dict) or node.get("online") is not True:
                    raise RuntimeError("an IPMI worker is offline; inspect ./labctl status")
                ironic = node.get("ironic") or {}
                if ironic.get("target_provision_state") or ironic.get("maintenance"):
                    raise RuntimeError("a lab node is provisioning or in maintenance")
        done.append(label)
    return done


class Host:
    """A bounded, single-request-at-a-time pipe. One process owns one GPU lock."""
    def __init__(self, target):
        bootstrap = "import json,sys;exec(json.loads(sys.stdin.readline()))"
        self.cmd = SSH + [target, shlex.join(["python3", "-u", "-c", bootstrap])]
        self.p = None

    def open(self):
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        return self.exchange((HERE / "worker.py").read_text(), 120)

    def exchange(self, msg, timeout):
        wire = (json.dumps(msg, allow_nan=False) + "\n").encode()
        start = time.monotonic()
        self.p.stdin.write(wire)
        self.p.stdin.flush()
        result = bytearray()
        while True:
            left = timeout - (time.monotonic() - start)
            if left <= 0 or not select.select([self.p.stdout], [], [], left)[0]:
                raise RuntimeError("Spark worker timed out")
            block = os.read(self.p.stdout.fileno(), 65536)
            if not block:
                raise RuntimeError("Spark closed the SSH pipe; verify keys, Python and host reachability")
            result.extend(block)
            if len(result) > 8 * 1024**2:
                raise RuntimeError("worker response too large")
            if result.endswith(b"\n"):
                obj = json.loads(result)
                if "error" in obj:
                    raise RuntimeError(obj["error"])
                return obj

    def prepare(self, config):
        return self.exchange({"op": "prepare", "config": config}, 7200)

    def trial(self, variant):
        return self.exchange({"op": "trial", "variant": variant,
                              "bench": (HERE / "bench.py").read_text()}, 3000)

    def close(self, abort=False):
        if self.p is None:
            return
        if abort and self.p.poll() is None:
            self.p.terminate()
        try:
            self.p.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.p.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
        self.p.stdout.close()
