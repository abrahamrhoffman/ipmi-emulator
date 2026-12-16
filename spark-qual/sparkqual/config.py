"""A bounded, declarative run specification. No shell fragments or Docker options."""
from pathlib import Path
import hashlib
import json
import re

from .bench import _validate
from .gate import validate_policy

HERE = Path(__file__).resolve().parent
DEFAULT = HERE / "profile.json"
VARIANTS = ("baseline", "candidate")
SCENARIOS = ("healthy", "regression", "wrong-answer", "noisy")
IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9_][\w.-]*|@sha256:[a-f0-9]{64})")


def dump(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":"))


def digest(obj):
    return hashlib.sha256(dump(obj).encode()).hexdigest()


def version():
    return digest({f.name: f.read_text() for f in sorted(HERE.glob("*.py"))})


def validate(cfg, smoke=False):
    if set(cfg) != {"model", "baseline", "candidate", "workload", "rounds", "policy"}:
        raise ValueError("unexpected or missing profile keys")
    m = cfg["model"]
    if (set(m) != {"repo", "revision", "sha256"} or
            not re.fullmatch(r"[\w-][\w.-]*/[\w-][\w.-]*", m["repo"]) or
            not re.fullmatch(r"[0-9a-f]{40}", m["revision"]) or
            not re.fullmatch(r"[0-9a-f]{64}", m["sha256"])):
        raise ValueError("expected a model repo, full git revision and safetensors SHA-256")
    for key in VARIANTS:
        v = cfg[key]
        if (set(v) != {"image", "prefix_cache"} or type(v["prefix_cache"]) is not bool or
                not IMAGE.fullmatch(v["image"]) or v["image"].endswith(":latest")):
            raise ValueError(f"{key} needs a tagged or digest-pinned image and prefix_cache bool")
    w = cfg["workload"]
    _validate(w)
    permitted = {"model", "seed", "requests", "max_tokens", "concurrency", "warmup",
                 "timeout_s", "check_tokens", "checks", "prompts", "chat_template_kwargs"}
    if (set(w) - permitted or not re.fullmatch(r"[A-Za-z0-9][\w.-]*", w["model"]) or
            w["requests"] > 1024 or w["concurrency"] > min(16, w["requests"]) or
            w["max_tokens"] > 1024 or w["check_tokens"] > 256 or w["seed"] >= 2**31 or
            len(w["checks"]) > 64 or w["warmup"] > 64 or w["timeout_s"] > 600):
        raise ValueError("invalid workload field or request budget exceeded")
    rounds = cfg["rounds"]
    policy = cfg["policy"]
    if (type(rounds) is not int or type(policy["min_pairs"]) is not int or
            (smoke and rounds != 1) or
            (not smoke and (rounds % 2 or not 2 <= rounds <= 64 or rounds < policy["min_pairs"]))):
        raise ValueError("plan an even number of paired rounds from min_pairs to 64")
    validate_policy(policy, rounds)
    if len(dump(cfg)) > 65536:
        raise ValueError("profile too large")
    return cfg


def load(path, candidate=None):
    cfg = json.loads(path.read_text())
    if candidate:
        cfg["candidate"] = dict(cfg["baseline"], image=candidate)
    return validate(cfg)
