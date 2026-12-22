"""Run both CPU fixtures through the compiled gate, checking both processes."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from subprocess import run

HERE = Path(__file__).resolve().parent


def evaluate(policy, variant, roster):
    data = run([HERE / "probe", variant, policy], check=True, capture_output=True).stdout
    proc = run([HERE / "gate", policy, "toy", "1", roster], input=data, capture_output=True)
    decision = json.loads(proc.stdout)
    target = ("PROMOTE", 0) if variant == "control" else ("ROLLBACK", 1)
    if (decision["decision"], proc.returncode) != target or decision["pooled"] != "PROMOTE":
        raise RuntimeError(decision)
    return decision


def demo():
    result = {}
    with TemporaryDirectory() as tmp:
        for policy in ("local", "combined"):
            roster = Path(tmp) / f"{policy}.csv"
            with roster.open("wb") as out:
                run([HERE / "probe", "control", policy], check=True, stdout=out)
            result[policy] = {name: evaluate(policy, name, roster)
                              for name in ("control", "candidate")}
    return result


if __name__ == "__main__":
    print(json.dumps(demo(), indent=2))
