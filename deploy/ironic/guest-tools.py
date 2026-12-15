#!/usr/bin/env python3
"""Cloud-init runs this in the deployed VM. The lock travels on its config drive."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.request


def install(base, manifest, verify_only=False):
    arch = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
    if arch != manifest["arch"]:
        raise RuntimeError("Wrong guest package architecture")
    fetch = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with tempfile.TemporaryDirectory(prefix="ipmi-debs-") as temp:
        files = []
        for name, checksum in manifest["packages"].items():
            if Path(name).name != name or not name.endswith(".deb"):
                raise ValueError("Invalid package filename")
            with fetch.open(base + "/" + name, timeout=40) as response:
                data = response.read(8 * 1024 * 1024)
            if hashlib.sha256(data).hexdigest() != checksum:
                raise RuntimeError(f"Checksum mismatch for {name}")
            path = Path(temp) / name
            path.write_bytes(data)
            files.append(path)
        if not verify_only:
            subprocess.run(["dpkg", "--skip-same-version", "--refuse-downgrade", "-i", *files],
                           check=True, env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})


if __name__ == "__main__":
    install(sys.argv[1], json.loads(sys.argv[2]))
