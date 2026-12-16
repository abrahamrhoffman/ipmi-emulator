"""Exercise two isolated, real containers on a disposable Linux CI host only."""
import json
import subprocess
import sys


def evidence(doc):
    # Only disposable CI containers, never a LAN rollout. Exclude machine IDs.
    fields = ("run_id", "mode", "state", "reason", "created_at", "updated_at", "manifest_sha",
              "service_sha", "signer", "candidate", "policy", "step", "stages", "nodes", "events")
    if doc["mode"] != "docker":
        raise AssertionError("only CI evidence may enter this log")
    print("::group::" + doc["state"] + " · synthetic Docker rollout evidence")
    print("SPARKDEPLOY_SNAPSHOT " + json.dumps({k: doc[k] for k in fields}, separators=(",", ":")))
    print("::endgroup::")


def call(action, *opts, code=0):
    p = subprocess.run([sys.executable, "-I", "SparkDeploy.pyz", action, "--docker", "--json", *opts],
                       text=True, capture_output=True, timeout=1300)
    if not p.stdout:
        raise AssertionError(p.stderr[-400:])
    s = json.loads(p.stdout)
    print(action, p.returncode, s.get("state"), s.get("reason", s.get("error", "")), flush=True)
    if p.returncode != code:
        raise AssertionError([e["message"] for e in s.get("events", [])][-5:])
    return s


if __name__ == "__main__":
    call("doctor")
    fail = call("run", "--drill", "--request-id", "fault-demo", code=1)
    assert fail["state"] == "rolled_back" and fail["step"] == 0
    assert all(x["config"]["percent"] == 0 for x in fail["nodes"].values())
    assert sum(e["data"]["errors"] for e in fail["events"] if e["kind"] == "probe") == 2
    assert not any(e["node"] == "spark1" and e["kind"] == "intent" and
                   e["data"]["config"]["percent"] for e in fail["events"])
    assert call("run", "--drill", "--request-id", "fault-demo", code=1) == fail
    paused = call("run", "--pause-after", "1", code=2)
    assert paused["state"] == "paused" and paused["step"] == 1
    assert paused["nodes"]["spark0"]["config"]["percent"] == 10
    assert paused["nodes"]["spark1"]["config"]["percent"] == 0
    assert call("status") == paused
    full = call("resume")
    assert full["state"] == "promoted" and full["step"] == 6
    assert all(x["config"]["percent"] == 100 for x in full["nodes"].values())
    probes = [e["data"] for e in full["events"] if e["kind"] == "probe"]
    assert len(probes) == 28 and all(r["errors"] == 0 and r["mismatches"] == 0 for r in probes)
    reverted = call("rollback")
    assert all(x["config"]["percent"] == 0 for x in reverted["nodes"].values())
    assert not call("remove")["nodes"]
    assert not subprocess.check_output(["docker", "ps", "-aq", "--filter", "name=sparkdeploy-ci-"]).strip()
    evidence(fail)
    evidence(full)
    print("Verified isolated canary rejection, retry, resume, promotion, rollback and removal.")
    print(sum(x["requests"] for x in probes), "HTTP requests passed the clean rollout.")
