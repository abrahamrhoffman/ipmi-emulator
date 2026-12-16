"""Build the portable CLI from the explicit source allowlist. No host files."""
from pathlib import Path
import hashlib
import zipfile

ROOT = Path(__file__).resolve().parent
FILES = ["sparkdeploy/" + f for f in ("__init__.py", "__main__.py", "fleet.py", "lab.py", "engine.py",
         "report.py", "worker.py", "default.json")] + ["service/main.go", "service/go.mod", "service/Dockerfile"]
LOADER = '''import os, runpy, sys, tempfile, zipfile
if sys.version_info < (3,10):
    sys.exit("SparkDeploy needs Python 3.10+")
os.umask(0o077)
sys.dont_write_bytecode = True
with tempfile.TemporaryDirectory(prefix="sparkdeploy-") as tmp:
    with zipfile.ZipFile(sys.argv[0]) as z:
        for f in {files!r}:
            z.extract(f, tmp)
    sys.path.insert(0, tmp)
    runpy.run_module("sparkdeploy.__main__", run_name="__main__")
'''


def build(target):
    with zipfile.ZipFile(target, "w") as z:
        for name in ["__main__.py", *FILES]:
            data = LOADER.format(files=FILES).encode() if name == "__main__.py" else (ROOT / name).read_bytes()
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            z.writestr(entry, data)
    return hashlib.sha256(target.read_bytes()).hexdigest()


if __name__ == "__main__":
    print(build(ROOT / "SparkDeploy.pyz"), "SparkDeploy.pyz")
