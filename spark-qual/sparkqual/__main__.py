"""CLI for the developer workstation. Physical work requires an explicit --live."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from . import PORTABLE, config, controller

ROOT = Path(__file__).resolve().parents[1]


def cli(argv=None):
    p = argparse.ArgumentParser(prog="python3 SparkQual.pyz" if PORTABLE else "./qualify",
                                description=__doc__)
    subs = p.add_subparsers(dest="cmd", required=True)
    for name, help_text in [
        ("doctor", "check the existing IPMI lab and both physical GPUs"),
        ("demo", "run deterministic local fixtures without contacting either Spark"),
        ("smoke", "one pair per GPU for wiring and correctness, never promotable"),
        ("run", "qualify a configuration or image on both Sparks"),
        ("replay", "repeat a saved experiment, refusing version drift"),
        ("promote", "record an approved build in the local release history"),
        ("rollback", "restore the previous local approval")]:
        s = subs.add_parser(name, help=help_text)
        if name != "doctor":
            results_root = Path.home() / "SparkQual" if PORTABLE else ROOT
            s.add_argument("--results", type=Path, default=results_root / "results")
        if name in ("doctor", "smoke", "run", "replay"):
            s.add_argument("--lab-root", type=Path,
                           help="original ipmi-emulator checkout with labctl and optional .lab-hosts")
            s.add_argument("--verify-lab", action="store_true", help="also run labctl test all")
        if name in ("smoke", "run", "replay"):
            s.add_argument("--live", action="store_true", required=name != "replay",
                           help="allow Docker GPU workloads on both machines")
        if name in ("demo", "run", "smoke"):
            s.add_argument("--profile", type=Path, default=config.DEFAULT)
        if name == "demo":
            s.add_argument("--scenario", choices=config.SCENARIOS, default="healthy")
        if name in ("run", "smoke"):
            s.add_argument("--candidate-image", help="compare a new vLLM image at identical settings")
        if name in ("promote", "replay"):
            s.add_argument("run_id")
    a = p.parse_args(argv)
    os.umask(0o077)
    supplied_lab = getattr(a, "lab_root", None)
    if PORTABLE and supplied_lab is None and (a.cmd == "doctor" or getattr(a, "live", False)):
        supplied_lab = Path.cwd()
    lab = (supplied_lab or ROOT.parent).resolve()
    if supplied_lab is not None and not (lab / "labctl").is_file():
        raise ValueError("--lab-root must point to your ipmi-emulator checkout containing labctl")
    if a.cmd == "doctor":
        controller.doctor(lab, a.verify_lab)
        return 0
    base = a.results.resolve()
    if a.cmd in ("promote", "rollback"):
        change = controller.record_decision(base, a.cmd, getattr(a, "run_id", None))
        print("Local release record only. No deployed service changed.")
        print(json.dumps(change, indent=2))
        return 0
    prev = None
    live = getattr(a, "live", False)
    verify = getattr(a, "verify_lab", False)
    smoke = a.cmd == "smoke"
    scenario = getattr(a, "scenario", "healthy")
    if a.cmd == "replay":
        prev = controller.read_report(base, a.run_id)
        if prev["mode"] != ("live" if live else "demo"):
            p.error("live replays require --live; demo replays must omit --live")
        if prev["tool_sha256"] != config.version():
            raise ValueError("workflow changed; use the original checkout for replay")
        cfg, scenario, smoke = prev["config"], prev["scenario"], prev["smoke"]
        if config.digest(cfg) != prev["config_sha256"]:
            raise ValueError("stored profile mismatch")
        config.validate(cfg, smoke=smoke)
        verify = verify or "labctl test all" in prev["lab_checks"]
    else:
        cfg = config.load(a.profile, getattr(a, "candidate_image", None))
    result = controller.run(cfg, base, lab, live=live, scenario=scenario,
                            smoke=smoke, verify=verify, previous=prev)
    gate = result["gate"]
    verdict = gate["verdict"]
    print("Hardware" if live else "Simulation", verdict.upper())
    for reason in gate["reasons"]:
        print("  -", reason)
    print("Report:", base / result["run_id"] / "report.html")
    if smoke and verdict == "inconclusive" and all(r["correct"] for r in result["rows"]):
        print("Smoke checks complete. Run the full experiment to qualify.")
    return {"pass": 0, "fail": 1, "inconclusive": 2, "error": 3}[verdict]


if __name__ == "__main__":
    try:
        sys.exit(cli())
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"SparkQual: {exc}", file=sys.stderr)
        sys.exit(3)
