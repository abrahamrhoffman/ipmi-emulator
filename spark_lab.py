"""Client-side inventory and readiness contract shared by both Spark tools."""
from contextlib import contextmanager
import json
from pathlib import Path
import re
import subprocess

HOSTS = ("spark0", "spark1")


def inventory(lab):
    if not (lab / "labctl").is_file():
        raise ValueError("Expected an IPMI checkout containing labctl. Check --lab-root.")
    path = lab / ".lab-hosts"
    names = path.read_text().splitlines() if path.exists() else HOSTS
    if (len(names) != 2 or len(set(names)) != 2 or
            not all(re.fullmatch(r"(?:[\w.][\w.-]*@)?[\w][\w.-]*", v) for v in names)):
        raise ValueError("Expected two distinct SSH destinations in .lab-hosts (spark0, then spark1).")
    return dict(zip(HOSTS, names))


@contextmanager
def experiment_lock(live):
    """Serialize the two physical experiments for this workstation account."""
    if not live:
        yield
        return
    import fcntl
    directory = Path.home() / ".cache" / "ipmilab"
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (directory / "spark.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another live qualification or rollout is running on this client.") from None
        yield


def lab_check(lab, verify=False):
    """Only accept affirmative controller evidence. Never relay raw lab output."""
    def query(*args):
        label = "labctl " + " ".join(args)
        try:
            proc = subprocess.run([str(lab / "labctl"), *args], cwd=lab, timeout=420 if args[0] == "test" else 90,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  check=True)
            return json.loads(proc.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise RuntimeError(f"{label} failed. Check the lab and controller version.") from None

    status = query("readiness")
    if not isinstance(status, dict) or status.get("ready") is not True or status.get("blockers") != []:
        raise RuntimeError("Lab activity or readiness unknown. Inspect ./labctl readiness before continuing.")
    checks = ["labctl readiness"]
    if verify:
        nodes = query("test", "all")
        if (not isinstance(nodes, dict) or set(nodes) != {"node-arm-01", "node-x86-01"} or
                not all(isinstance(n, dict) and n.get("ok") is True for n in nodes.values())):
            raise RuntimeError("Expected both guests to pass ./labctl test all")
        checks.append("labctl test all")
    return checks
