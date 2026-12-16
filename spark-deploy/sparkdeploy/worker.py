"""One SparkDeploy RPC over SSH. Only the dedicated, pinned container is mutable."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path.home() / "ipmi-emulator" / "sparkdeploy"
LABEL = "org.ipmilab.sparkdeploy"
FILES = {"Dockerfile", "main.go", "go.mod"}
HEX = re.compile("[a-f0-9]{64}")


class Rejected(RuntimeError):
    """Safe to relay to the controller. Never include request bytes or Docker logs."""


def require(ok, message):
    if not ok:
        raise Rejected(message)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def command(*args, stdin="", timeout=30):
    try:
        p = subprocess.run(args, text=True, input=stdin, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Rejected(f"{args[0]} {args[1]} unavailable or timed out") from exc
    if p.returncode:
        if args[0] == "ssh-keygen":
            raise Rejected("release signature verification failed")
        if args[1] == "build":
            raise Rejected("docker build failed, check builder, disk and Go base image access")
        raise Rejected(f"docker {args[1]} failed (exit {p.returncode})")
    return p.stdout.strip()


def doctor(ci):
    machine = Path("/etc/machine-id").read_text().strip()
    require(re.fullmatch("[0-9a-f]{32}", machine), "invalid Linux machine ID")
    if not ci:
        # These Sparks share a Linux machine ID. Bind the target to its existing
        # SSH host key as well, independent of the login alias and Docker state.
        try:
            public = Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text()
        except OSError:
            raise Rejected("cannot read the Ed25519 SSH host public key") from None
        machine = canonical([machine, pinned_key(public)])
    require(shutil.which("ssh-keygen"), "ssh-keygen required for release verification")
    docker = command("docker", "info", "--format", "{{.ServerVersion}}")
    require(docker, "Docker daemon unavailable")
    return {"machine": sha(machine), "arch": platform.machine(), "docker": docker}


def pinned_key(raw):
    require(isinstance(raw, str) and "\n" not in raw.strip() and "\r" not in raw.strip(),
            "expected one public key")
    parts = raw.split()
    require(len(parts) >= 2 and parts[0] == "ssh-ed25519", "expected Ed25519 public key")
    try:
        blob = base64.b64decode(parts[1], validate=True)
    except ValueError:
        raise Rejected("invalid Ed25519 public key") from None
    require(len(blob) == 51 and blob.startswith(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"),
            "invalid Ed25519 public key")
    return " ".join(parts[:2])


def save(root, state):
    """Durably record trust and sequence before touching the data plane."""
    with tempfile.NamedTemporaryFile("w", dir=root, delete=False) as f:
        f.write(canonical(state))
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, root / "state.json")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify(root, state, msg):
    payload, signature = msg["payload"], msg["signature"]
    with tempfile.TemporaryDirectory(dir=root) as td:
        allowed, sig = Path(td) / "signers", Path(td) / "release.sig"
        allowed.write_text("controller " + state["key"] + "\n")
        sig.write_text(signature)
        command("ssh-keygen", "-Y", "verify", "-I", "controller", "-n", "sparkdeploy",
                "-f", str(allowed), "-s", str(sig), stdin=payload)
    doc = json.loads(payload)
    require(isinstance(doc, dict) and set(doc) == {
        "node", "service_sha", "expected", "revision", "config", "sequence"
    }, "unexpected signed release fields")
    require(doc["node"] == msg["node"] and doc["service_sha"] == state["service_sha"],
            "release bound to different target or service")
    require(doc["revision"] == sha(canonical(doc["config"])), "invalid configuration hash")
    require(doc["expected"] == "empty" or HEX.fullmatch(doc["expected"]), "invalid prior revision")
    seq, digest = doc["sequence"], sha(payload)
    require(type(seq) is int and seq > 0 and
            (seq > state["sequence"] or
             (seq == state["sequence"] and digest == state.get("payload_sha"))),
            "stale sequence or conflicting retry")
    return seq, digest, {k: doc[k] for k in ("expected", "revision", "config")}


def container(name, state):
    cid = command("docker", "ps", "-a", "--no-trunc", "--filter", f"name=^/{name}$",
                  "--format", "{{.ID}}")
    if not cid:
        return None, None
    require(HEX.fullmatch(cid), "ambiguous container identity")
    meta = command("docker", "container", "inspect", "--format",
                   "{{.Name}} {{.State.Status}} {{json .Config.Labels}}", cid)
    actual, status, raw = meta.split(" ", 2)
    labels = json.loads(raw) or {}
    require(actual == "/" + name and labels.get(LABEL) == state["owner"]
            and labels.get(LABEL + ".service") == state["service_sha"]
            and labels.get(LABEL + ".signer") == sha(canonical(state["key"])),
            "refusing to touch a container with different ownership")
    # All subsequent operations use this full ID, never a replaceable name.
    return cid, status


def launch(name, state, files):
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "context"
        path.mkdir(mode=0o700)
        for filename, body in files.items():
            (path / filename).write_text(body, encoding="utf-8")
        iid = Path(td) / "iid"
        command("docker", "build", "--network=none", "--iidfile", str(iid),
                "--quiet", str(path), timeout=600)
        image = iid.read_text().strip()
    require(image.startswith("sha256:") and HEX.fullmatch(image[7:]), "invalid built image ID")
    cid = command("docker", "run", "-d", "--pull=never", "--name", name,
                  "--label", LABEL + "=" + state["owner"],
                  "--label", LABEL + ".service=" + state["service_sha"],
                  "--label", LABEL + ".signer=" + sha(canonical(state["key"])),
                  "--network", "none", "--read-only", "--cap-drop", "ALL",
                  "--security-opt", "no-new-privileges", "--pids-limit", "96",
                  "--memory", "256m", "--cpus", "1", "-e", "GOMAXPROCS=2", image)
    require(HEX.fullmatch(cid) and cid == container(name, state)[0],
            "cannot confirm new container ownership")
    return cid


def rpc(cid, op, body=None):
    raw = command("docker", "exec", "-i", cid, "/route", op,
                  stdin="" if body is None else canonical(body))
    result = json.loads(raw)
    require(isinstance(result, dict) and "error" not in result, "invalid service response")
    return result


def ready(cid):
    for _ in range(30):
        try:
            return rpc(cid, "inspect")
        except Rejected:
            time.sleep(0.2)
    raise Rejected("routing service failed readiness")


def dispatch(root, name, msg):
    op, digest, key = msg["op"], msg["service_sha"], pinned_key(msg["public_key"])
    if op == "bootstrap":
        files = msg["files"]
        require(isinstance(files, dict) and set(files) == FILES
                and all(isinstance(v, str) and v for v in files.values())
                and sha(canonical(files)) == digest, "invalid service bundle or digest")
    path = root / "state.json"
    if not path.exists():
        require(op == "bootstrap", "bootstrap required before this operation")
        save(root, dict(owner=secrets.token_hex(16), service_sha=digest, key=key, sequence=0))
    state = json.loads(path.read_text())
    require(state["service_sha"] == digest and state["key"] == key,
            "pinned service or signer differs")
    cid, status = container(name, state)
    if op == "bootstrap":
        if not cid:
            cid = launch(name, state, files)
        elif status in ("created", "exited"):
            command("docker", "start", cid)
        else:
            require(status == "running", "service unavailable for bootstrap")
        return dict(ready(cid), sequence=state["sequence"])
    if op == "remove":
        if cid:
            command("docker", "rm", "-f", cid)
        return {"removed": True}
    require(cid and status == "running", "service unavailable, run bootstrap")
    if op == "probe":
        return rpc(cid, op, {"revision": msg["revision"]})
    if op == "inspect":
        return dict(rpc(cid, op), sequence=state["sequence"])

    seq, payload_sha, body = verify(root, state, msg)
    current = rpc(cid, "inspect")["revision"]
    require(current in (body["expected"], body["revision"]), "revision changed before apply")
    # A lost response may leave the high-water mark ahead of the serving
    # revision. The same signed intent can safely retry the Go service's CAS.
    if seq > state["sequence"]:
        state.update(sequence=seq, payload_sha=payload_sha)
        save(root, state)
    result = rpc(cid, "apply", body)
    require(result.get("revision") == body["revision"] and result.get("config") == body["config"],
            "routing service reported an unexpected revision")
    return dict(result, sequence=seq)


def handle(msg):
    op, node, ci = msg["op"], msg["node"], msg.get("ci", False)
    require(op in ("doctor", "bootstrap", "inspect", "apply", "probe", "remove"),
            "invalid worker operation")
    require(node in ("spark0", "spark1") and type(ci) is bool, "invalid target")
    require(platform.system() == "Linux" and (ci or platform.machine() in ("aarch64", "arm64")),
            "physical mode requires Linux ARM64")
    if op == "doctor":
        return doctor(ci)
    scope = "ci" if ci else "live"
    root = ROOT / scope / node
    if op == "remove" and not (root / "state.json").exists():
        # An incomplete bootstrap may never have established trust. Never
        # search for a container to remove without our ownership record.
        return {"removed": True}
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    require(not root.is_symlink() and root.stat().st_uid == os.getuid()
            and root.stat().st_mode & 0o077 == 0, "worker needs private state directory")
    with (root / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return dispatch(root, f"sparkdeploy-{scope}-{node}", msg)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        request = sys.stdin.readline(1 << 20)
        require(request.endswith("\n"), "expected a bounded JSON line")
        response = handle(json.loads(request))
    except Rejected as e:
        response = {"error": str(e)}
    except Exception as e:
        response = {"error": "worker failed: " + type(e).__name__}
    print(json.dumps(response, allow_nan=False), flush=True)
