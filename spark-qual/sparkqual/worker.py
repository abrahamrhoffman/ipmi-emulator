"""Standalone host worker. The controller sends this source over a private SSH pipe.

Runs on the *physical* ARM64 host. Never changes VM state or publishes a port.
Each RPC is one JSON line. The SSH session holds the lock across all paired trials.
"""
import fcntl
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path.home() / "ipmi-emulator" / "sparkqual"
GIB = 1024**3
FILES = ("config.json", "generation_config.json", "merges.txt", "tokenizer.json",
         "tokenizer_config.json", "vocab.json", "model.safetensors")
LABEL = "org.ipmilab.sparkqual"
HEALTH = ("import urllib.request; "
          "urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=3).close()")


def capture(*args, data=None, timeout=45, check=True):
    p = subprocess.run(args, input=data if data is not None else "", text=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if check and p.returncode:
        reason = p.stderr.strip() or p.stdout.strip() or f"exit {p.returncode}"
        raise RuntimeError(f"{' '.join(args[:2])}: {reason[-480:]}")
    if args[:2] == ("docker", "logs"):
        return (p.stdout + p.stderr).strip() if p.returncode == 0 else ""
    return p.stdout.strip() if p.returncode == 0 else ""


def fingerprint(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for buf in iter(lambda: f.read(1024 * 1024), b""):
            h.update(buf)
        return h.hexdigest()


def gpu_info():
    raw = capture("nvidia-smi", "--query-gpu=name,uuid,driver_version",
                  "--format=csv,noheader,nounits")
    if len(raw.splitlines()) != 1:
        raise RuntimeError("expected exactly one physical GB10 GPU")
    gpu, uid, driver = (s.strip() for s in raw.split(","))
    if "GB10" not in gpu.upper() or not uid.startswith("GPU-"):
        raise RuntimeError("expected a GB10 with a readable GPU UUID")
    return {"gpu": gpu, "driver": driver,
            "device_id": hashlib.sha256(uid.encode()).hexdigest()[:20]}


def available():
    values = {l.split(":")[0]: int(l.split()[1]) for l in
              Path("/proc/meminfo").read_text().splitlines() if l.startswith(("MemTotal:", "MemAvailable:"))}
    total, free = (values[k] / 1024**2 for k in ("MemTotal", "MemAvailable"))
    # vLLM's utilisation target is a fraction of unified system memory.
    if free < 0.20 * total + 10:
        raise RuntimeError(f"only {free:.1f} GiB available; need 20% of RAM plus 10 GiB spare")
    active = capture("nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits")
    if active.strip():
        raise RuntimeError("another GPU compute process is active or process status is unavailable")
    return round(free, 2)


def telemetry():
    result = {}
    for name, field in (("temperature_c", "temperature.gpu"), ("power_w", "power.draw"),
                        ("utilization_pct", "utilization.gpu")):
        try:
            out = capture("nvidia-smi", "--query-gpu=" + field,
                          "--format=csv,noheader,nounits", check=False, timeout=5)
            if re.fullmatch(r"\d+(?:\.\d+)?", out):
                result[name] = float(out)
        except subprocess.TimeoutExpired:
            pass
    return result


def inspect_host():
    if platform.machine() not in ("aarch64", "arm64"):
        raise RuntimeError("connect to the physical ARM64 Spark, not a guest")
    info = gpu_info()
    info["kernel"] = platform.release()
    info["docker"] = capture("docker", "info", "--format", "{{.ServerVersion}}")
    info["cached_free_gib"] = round(shutil.disk_usage(ROOT).free / GIB, 2)
    if capture("docker", "ps", "-aq", "--filter", "label=" + LABEL):
        raise RuntimeError("an earlier SparkQual container remains; inspect it before retrying")
    info["ram_free_gib"] = available()
    info["sensors"] = telemetry()
    return info


def ensure_model(model):
    dest = ROOT / "models" / model["revision"]
    dest.mkdir(parents=True, exist_ok=True)
    sums = {}
    if dest.is_symlink():
        raise RuntimeError("model path must be a local directory")
    for name in FILES:
        path = dest / name
        if path.is_symlink():
            raise RuntimeError("model cache must not contain symlinks")
        if not path.exists():
            tmp = path.with_suffix(path.suffix + ".partial")
            url = "https://huggingface.co/{repo}/resolve/{revision}/".format(**model) + name
            try:
                with urllib.request.urlopen(url, timeout=120) as r, tmp.open("wb") as f:
                    shutil.copyfileobj(r, f, length=1024**2)
                if name == "model.safetensors" and fingerprint(tmp) != model["sha256"]:
                    raise RuntimeError("model SHA-256 mismatch; check the configured revision")
                if name.endswith(".json"):
                    json.loads(tmp.read_text())
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
        sums[name] = fingerprint(path)
    if sums["model.safetensors"] != model["sha256"]:
        raise RuntimeError("cached model SHA-256 mismatch")
    # The entrypoint may have a different UID and no DAC_OVERRIDE. The mounted
    # directory contains only public model data. Its parent stays private.
    for name in FILES:
        (dest / name).chmod(0o644)
    dest.chmod(0o755)
    return dest, sums


def ensure_image(ref):
    cmd = ("docker", "image", "inspect", "--format",
           "{{.Id}} {{.Architecture}} {{json .RepoDigests}}", ref)
    raw = capture(*cmd, check=False)
    if not raw:
        docker_root = capture("docker", "info", "--format", "{{.DockerRootDir}}")
        location = docker_root if os.access(docker_root, os.X_OK) else "/"
        if shutil.disk_usage(location).free < 35 * GIB:
            raise RuntimeError("keep 35 GiB free for a new serving image")
        capture("docker", "pull", "--platform", "linux/arm64", ref, timeout=2700)
        raw = capture(*cmd)
    image_id, arch, digests = raw.split(" ", 2)
    if arch != "arm64" or not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id):
        raise RuntimeError("expected an ARM64 image with a content ID")
    return {"id": image_id, "digests": json.loads(digests) or []}


def command(name, image_id, path, workload, variant):
    return [
        "docker", "run", "-d", "--pull=never", "--name", name, "--label", LABEL + "=1",
        "--gpus", "all", "--network", "none", "--shm-size=2g", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--mount", f"type=bind,src={path},dst=/model,readonly",
        "-e", "HF_HUB_OFFLINE=1", "-e", "VLLM_NO_USAGE_STATS=1", "-e", "VLLM_HOST_IP=127.0.0.1",
        "--entrypoint", "vllm", image_id, "serve", "/model", "--host", "127.0.0.1",
        "--port", "8000", "--served-model-name", workload["model"],
        "--max-model-len", "2048", "--max-num-seqs", str(workload["concurrency"]),
        "--gpu-memory-utilization", "0.20", "--dtype", "bfloat16",
        "--generation-config", "vllm", "--seed", str(workload["seed"]), "--enforce-eager",
        "--enable-prefix-caching" if variant["prefix_cache"] else "--no-enable-prefix-caching",
    ]


def wait_ready(cid):
    deadline = time.monotonic() + 720
    while time.monotonic() < deadline:
        if capture("docker", "inspect", "--format", "{{.State.Running}}", cid) != "true":
            raise RuntimeError("vLLM exited during startup")
        if capture("docker", "exec", cid, "python3", "-c", HEALTH + ";print('ok')",
                   check=False, timeout=15) == "ok":
            return
        time.sleep(3)
    raise RuntimeError("vLLM readiness timed out after 720 seconds")


def trial(spec, variant, model_path, image_id, source):
    free = available()
    before = telemetry()
    start = time.monotonic()
    name = "sparkqual-" + uuid.uuid4().hex
    w = spec["workload"]
    cmd = command(name, image_id, model_path, w, spec[variant])
    cid = None
    try:
        cid = capture(*cmd, timeout=150)
        if not re.fullmatch(r"[a-f0-9]{64}", cid):
            raise RuntimeError("missing container ID")
        wait_ready(cid)
        startup = time.monotonic() - start
        # The client and server share an isolated loopback namespace. No SSH
        # streaming or Mac-to-LAN latency enters the measured token timings.
        program = source + """
from importlib import metadata
result = run_benchmark('http://127.0.0.1:8000/v1', """ + repr(w) + """)
libraries = {}
for key in ("vllm", "torch", "triton", "transformers", "nvidia-nccl-cu12", "nvidia-nccl-cu13"):
    try:
        libraries[key] = metadata.version(key)
    except metadata.PackageNotFoundError:
        pass
result["packages"] = libraries
print(json.dumps(result, allow_nan=False))
"""
        raw = capture("docker", "exec", "-i", cid, "python3", "-", data=program, timeout=1800)
        row = json.loads(raw)
        row.update(startup_s=startup, before=before, after=telemetry(),
                   ram_free_gib=free, image_id=image_id, argv=cmd[2:])
    except Exception as exc:
        logs = capture("docker", "logs", "--tail", "8", name, check=False)
        raise RuntimeError(f"{exc} {logs[-500:]}") from exc
    finally:
        # A create failure can leave a stopped container. Only ever remove our
        # randomly named instance, even on timeout, interruption or disconnect.
        mine = capture("docker", "inspect", "--format", '{{index .Config.Labels "' +
                       LABEL + '"}}', name, check=False)
        if mine == "1":
            capture("docker", "rm", "-f", name, timeout=90)
        elif cid:
            raise RuntimeError("could not confirm container cleanup for " + name)
    row["gpu_seconds"] = time.monotonic() - start
    return row


def emit(data):
    print(json.dumps(data, allow_nan=False), flush=True)


def main():
    os.umask(0o077)
    ROOT.mkdir(parents=True, exist_ok=True)
    lock = (ROOT / "active.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise RuntimeError("another SparkQual run holds the host lock") from None
    info = inspect_host()
    emit(info)
    spec = None
    for line in sys.stdin:
        msg = json.loads(line)
        if msg["op"] == "prepare" and spec is None:
            spec = msg["config"]
            if shutil.disk_usage(ROOT).free < 3 * GIB:
                raise RuntimeError("insufficient disk space for the model")
            images = {}
            for variant in ("baseline", "candidate"):
                ref = spec[variant]["image"]
                if ref not in images:
                    images[ref] = ensure_image(ref)
            path, sums = ensure_model(spec["model"])
            emit({"images": images, "files": sums})
        elif msg["op"] == "trial" and spec:
            variant = msg["variant"]
            if gpu_info() != {k: info[k] for k in ("gpu", "device_id", "driver")}:
                raise RuntimeError("GPU or driver changed during the run")
            emit(trial(spec, variant, path, images[spec[variant]["image"]]["id"], msg["bench"]))
        else:
            raise ValueError("invalid request sequence")


if __name__ == "__main__":
    def interrupted(*_):
        raise KeyboardInterrupt
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, interrupted)
    try:
        main()
    except Exception as e:
        emit({"error": str(e)[:1500]})
        sys.exit(1)
