"""Read-only readiness probe shared by the HTTPS API and the SSH launcher."""
import contextlib
import json
import sqlite3

from lab import controller


def check():
    """Report a fresh observation. This check does not reserve the hosts."""
    blockers = []
    try:
        records = controller.ironic("all")
        if not isinstance(records, list) or len(records) != len(controller.NODES):
            raise ValueError("Unexpected Ironic inventory")
        by_name = {record["name"]: record for record in records}
    except Exception:
        by_name = {}
    for name in controller.NODES:
        try:
            if controller.worker(name)["node_name"] != name:
                blockers.append(f"{name} worker identity mismatch")
        except Exception:
            blockers.append(f"{name} worker offline")
        record = by_name.get(name)
        if not isinstance(record, dict):
            blockers.append(f"{name} Ironic status unavailable")
            continue
        state = record.get("provision_state")
        if state not in ("absent", "enroll", "manageable", "available", "active"):
            blockers.append(f"{name} Ironic state is busy or unknown")
        elif state != "absent" and not {"maintenance", "target_provision_state"} <= record.keys():
            blockers.append(f"{name} Ironic status incomplete")
        elif record.get("maintenance", False) is not False:
            blockers.append(f"{name} Ironic maintenance is active or unknown")
        elif record.get("target_provision_state") is not None:
            blockers.append(f"{name} provisioning in progress")

    # A long-running operation can fall outside the 25 most recent jobs.
    try:
        with contextlib.closing(sqlite3.connect("file:/state/lab.db?mode=ro", uri=True, timeout=10)) as db:
            if db.execute("SELECT 1 FROM jobs WHERE state IS NULL OR "
                          "state NOT IN ('done', 'failed', 'interrupted') LIMIT 1").fetchone():
                blockers.append("Lab jobs are active or have unknown state")
    except sqlite3.Error:
        blockers.append("Lab jobs unavailable")
    return {"ready": not blockers, "blockers": blockers}


if __name__ == "__main__":
    print(json.dumps(check()))
