"""Two persistent SSH sessions using the IPMI lab's existing host inventory."""
import json
import os
import select
import shlex
import subprocess
import time
from pathlib import Path

from .lab import HOSTS, inventory as targets, lab_check

HERE = Path(__file__).resolve().parent
SSH = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12",
       "-o", "StrictHostKeyChecking=yes", "-o", "ServerAliveInterval=30",
       "-o", "ServerAliveCountMax=3"]


class Host:
    """A bounded, single-request-at-a-time pipe. One process owns one GPU lock."""
    def __init__(self, target, *, doctor=False):
        bootstrap = "import json,sys;exec(json.loads(sys.stdin.readline()))"
        command = ["python3", "-I", "-B", "-u", "-c", bootstrap]
        if doctor:
            command.append("--doctor")
        self.cmd = SSH + [target, shlex.join(command)]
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
