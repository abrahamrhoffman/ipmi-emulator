"""Exercise both Spark CLIs through labctl, with no access to the lab inventory."""
import fcntl
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def smoke(home):
    checkout = home / "lab checkout"
    checkout.mkdir()
    for name in ("config", "spark-qual/sparkqual", "spark-deploy/sparkdeploy", "spark-deploy/service"):
        shutil.copytree(ROOT / name, checkout / name, symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("labctl", "spark_lab.py", "spark-qual/qualify", "spark-deploy/deploy"):
        shutil.copy2(ROOT / name, checkout / name)

    # Keep even a broken dispatch from invoking the real SSH or Docker clients.
    tools = home / "bin"
    tools.mkdir()
    (tools / "python3").symlink_to(sys.executable)
    for name in ("ssh", "docker"):
        stub = tools / name
        stub.write_text('#!/bin/sh\necho "$0" >> "$HOME/unexpected"\nexit 99\n')
        stub.chmod(0o755)
    env = dict(HOME=str(home), PATH=str(tools), PYTHONDONTWRITEBYTECODE="1")

    def run(*args, code=0, usage=False):
        p = subprocess.run([checkout / "labctl", *args, "--json"], cwd=home, env=env,
                           text=True, capture_output=True, timeout=30)
        assert not (home / "unexpected").exists(), args
        assert p.returncode == code, (args, p.returncode, p.stderr, p.stdout[:300])
        if usage:
            assert "--live" in p.stderr and f"./labctl {args[0]} run" in p.stderr
        else:
            return json.loads(p.stdout)

    def qualify(*args, code=0):
        return run("qualify", *args, "--results", "trial results", code=code)

    def rollout(*args, code=0):
        return run("rollout", *args, "--home", "release state", code=code)

    for tool in ("qualify", "rollout"):
        run(tool, "run", code=2, usage=True)

    # An in-progress live tool blocks the other even with different results directories.
    lock = home / ".cache/ipmilab/spark.lock"
    lock.parent.mkdir(parents=True)
    with lock.open("a") as active:
        fcntl.flock(active, fcntl.LOCK_EX)
        for fn in (qualify, rollout):
            assert "Another live" in fn("run", "--live", code=3)["error"]
        assert qualify("demo")["mode"] == "demo"
    assert not (home / "release state/live/controller").exists()

    blocked = home / "busy lab/labctl"
    blocked.parent.mkdir()
    blocked.write_text("""#!/bin/sh
echo "$*" >> "$HOME/queries"
echo '{"ready":false,"blockers":["IPMI job active"]}'
""")
    blocked.chmod(0o755)
    for command in (("qualify", "doctor"), ("rollout", "doctor", "--live")):
        assert "error" in run(*command, "--lab-root", "busy lab", code=3)
    assert (home / "queries").read_text().splitlines() == ["readiness", "readiness"]

    shutil.copyfile(checkout / "spark-qual/sparkqual/profile.json", home / "my profile.json")
    trial = qualify("demo", "--profile", "my profile.json")
    ident = trial["run_id"]
    assert trial["mode"] == "demo" and trial["verdict"] == "pass"
    assert (home / "trial results" / ident / "run.json").is_file()
    assert qualify("status", ident)["run_id"] == ident
    replay = qualify("replay", ident)
    assert replay["verdict"] == "pass" and replay["replay_of"] == ident and replay["run_id"] != ident
    failed = qualify("demo", "--scenario", "regression", code=1)
    assert failed["verdict"] == "fail" and qualify("status", failed["run_id"]) == failed
    assert qualify("demo", "--scenario", "noisy", code=2)["verdict"] == "inconclusive"
    assert "error" in qualify("promote", ident, code=3)
    assert not (home / "trial results/approved.json").exists()

    (home / "my policy.json").write_text('{"max_batch":12,"prefix_cache":true}')
    plan = run("rollout", "plan", "--manifest", "my policy.json")
    assert plan["candidate"]["max_batch"] == 12
    drill = rollout("demo", "--drill", code=1)
    assert drill["state"] == "rolled_back" and drill["step"] == 0
    paused = rollout("run", "--demo", "--pause-after", "1", code=2)
    assert paused["state"] == "paused" and paused["step"] == 1
    assert rollout("status", "--demo") == paused
    assert rollout("resume", "--demo")["state"] == "promoted"
    assert "error" in rollout("remove", "--demo", code=3)
    assert rollout("rollback", "--demo")["state"] == "rolled_back"
    assert not rollout("remove", "--demo")["nodes"]
    assert (home / "release state/demo/latest.html").is_file()
    assert not (home / "release state/live/controller").exists()
    print("Verified labctl qualification and rollout JSON, exit codes and offline isolation")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="spark smoke ") as temp:
        smoke(Path(temp))
