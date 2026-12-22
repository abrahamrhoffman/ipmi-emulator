"""Run both CPU fixtures through the compiled gate, checking both processes."""
import json
from pathlib import Path
from subprocess import run

HERE = Path(__file__).resolve().parent


def evaluate(policy, variant):
    data = run([HERE / "probe", variant, policy], check=True, capture_output=True).stdout
    proc = run([HERE / "gate", policy, "toy", "1"], input=data, capture_output=True)
    decision = json.loads(proc.stdout)
    target = ("PROMOTE", 0) if variant == "control" else ("ROLLBACK", 1)
    if (decision["decision"], proc.returncode) != target or decision["pooled"] != "PROMOTE":
        raise RuntimeError(decision)
    return decision


def demo():
    return {policy: {name: evaluate(policy, name) for name in ("control", "candidate")}
            for policy in ("local", "combined")}


if __name__ == "__main__":
    print(json.dumps(demo(), indent=2))
