"""Check the published summaries offline using the lab's qualification and rollout code."""
import json
import math
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(ROOT / "spark-qual"), str(ROOT / "spark-deploy")]

from sparkqual import config, controller, gate
from sparkdeploy import engine, fleet


def read(name):
    return json.loads((HERE / (name + ".json")).read_text())


def qualification(run, profile):
    cfg = config.validate(profile, smoke=run["smoke"])
    assert run["mode"] == "live" and config.digest(cfg) == run["config_sha256"]
    assert run["files"]["model.safetensors"] == cfg["model"]["sha256"]
    w = cfg["workload"]
    rows = run["rows"]
    assert len(rows) == cfg["rounds"] * 4
    for row in rows:
        assert row["phase"] in (0, 1)
        assert controller.order(row["round"], row["phase"])[row["host"]] == row["variant"]
        assert len(row["checks"]) == len(w["checks"])
        correct = all(c["finish_reason"] == "stop" and c["actual"] == case["expected"]
                      for c, case in zip(row["checks"], w["checks"]))
        assert correct is row["correct"]
        assert row["output_tokens"] == w["max_tokens"] * w["requests"]
        assert math.isclose(row["tokens_s"], row["output_tokens"] / row["duration_s"])

    observed = gate.evaluate(rows, cfg["policy"], cfg["rounds"])
    assert observed == run["gate"]
    print(run["run_id"], observed["verdict"], len(rows), "trials")


def schedule(name, plan):
    # A probe records the number of completed stages, before the next commit.
    hosts = fleet.NODES
    for host in hosts:
        yield 0, host, 0, 0
    if name == "drill":
        yield 0, "spark0", 10, 2
        done = 0
    else:
        done = len(plan["stages"])
        for step in range(done):
            target = engine.desired(plan, step + 1)
            for _ in range(plan["policy"]["windows"]):
                for host in hosts:
                    yield step, host, target[host]["percent"], 0
            if name == "restored" and step == 0:
                for host in hosts:  # Resume rechecks the last checkpoint.
                    yield 1, host, target[host]["percent"], 0
    if name != "release":
        for host in reversed(hosts):
            yield done, host, 0, 0


def routing(name, run):
    assert run["mode"] == "live"
    plan = {k: run[k] for k in ("service_sha", "stages", "candidate", "policy")}
    assert fleet.sha(plan) == run["manifest_sha"]
    assert plan["stages"] == engine.STAGES and plan["policy"] == engine.POLICY
    windows = run["windows"]
    assert [(w["step"], w["node"], w["percent"], w["errors"])
            for w in windows] == list(schedule(name, plan))
    for w in windows:
        assert w["requests"] == 100 and w["mismatches"] == 0
        assert w["exposed"] == w["percent"] and 0 <= w["p95_ms"] <= plan["policy"]["max_p95_ms"]
    events = run["transitions"]
    assert run["step"] == (0 if name == "drill" else 6)
    assert [e["step"] for e in events if e["kind"] == "verified"] == list(range(1, run["step"] + 1))
    assert [e["step"] for e in events if e["kind"] == "paused"] == ([1] if name == "restored" else [])
    assert any(e["kind"] == "promoted" for e in events) == (name != "drill")
    if name == "release":
        assert run["state"] == "promoted"
        assert run["final_exposure_pct"] == dict.fromkeys(fleet.NODES, 100)
        for host in fleet.NODES:
            check = run["direct_checks"][host]
            assert check["config"] == engine.desired(plan, run["step"])[host]
            assert check["network_mode"] == "none" and check["read_only_root"]
            p = check["probe"]
            assert p["exposed"] == p["requests"] == 100 and p["errors"] == p["mismatches"] == 0
            assert 0 <= p["p95_ms"] <= plan["policy"]["max_p95_ms"]
    else:
        assert run["state"] == "rolled_back"
        assert run["final_exposure_pct"] == dict.fromkeys(fleet.NODES, 0)
        assert {e["node"] for e in events if e["kind"] == "restored"} == set(fleet.NODES)
    print(name, run["state"], sum(w["requests"] for w in windows), "controller requests")


def guests(nodes):
    assert set(nodes) == {"node-arm-01", "node-x86-01"}
    for name, n in nodes.items():
        assert n["inventory"]["active"] and n["ipmi"] == "2.0"
        assert n["cpu_verified"] and n["cuda_verified"]
        values = n["result_sha256"]
        assert set(values) == {"kcs", "graphics", "gpu-add", "gpu-matmul", "tpu-matmul"}
        assert all(re.fullmatch("[0-9a-f]{64}", digest) for digest in values.values())
        assert values["gpu-matmul"] == values["tpu-matmul"]
        assert values == nodes["node-arm-01"]["result_sha256"]
        print(name, "guest digests match, CUDA comparison recorded")


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run with assertions enabled")
    guests(read("guests"))
    runs = read("rollout")
    for name in ("drill", "restored", "release"):
        routing(name, runs[name])
    smoke = read("smoke")
    full = read("qualification")
    assert smoke["smoke"] and not full["smoke"]
    for key in ("source_commit", "tool_sha256", "images", "files", "packages", "hosts"):
        assert smoke[key] == full[key]
    qualification(smoke, smoke["config"])
    qualification(full, read("profile"))
