"""Build a standalone Python zipapp without bundling local results or host files."""
import hashlib
from pathlib import Path
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parent
BOOTSTRAP = '''"""Extract only the immutable program resources in a private temporary directory."""
import os
from pathlib import Path
import runpy
import sys
import tempfile
import zipfile

if sys.version_info < (3, 10):
    sys.exit("SparkQual requires Python 3.10 or newer")
sys.dont_write_bytecode = True
os.umask(0o077)
with tempfile.TemporaryDirectory(prefix="sparkqual-") as root:
    with zipfile.ZipFile(sys.argv[0]) as z:
        for name in z.namelist():
            if name.startswith("sparkqual/") and Path(name).parent == Path("sparkqual"):
                z.extract(name, root)
    sys.path.insert(0, root)
    import sparkqual
    sparkqual.PORTABLE = True
    sparkqual.REVISION = {revision!r}
    runpy.run_module("sparkqual.__main__", run_name="__main__")
'''


def source_revision():
    try:
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=ROOT, text=True,
                                           stderr=subprocess.DEVNULL).strip()
        if git("status", "--porcelain", "--", "build.py", "sparkqual", "../spark_lab.py"):
            return None
        return git("rev-parse", "HEAD")
    except (OSError, subprocess.CalledProcessError):
        return None


def build(path, revision):
    package = ROOT / "sparkqual"
    files = [*sorted(package.glob("*.py")), package / "profile.json"]
    with zipfile.ZipFile(path, "w") as out:
        def emit(name, data):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            out.writestr(info, data)
        emit("__main__.py", BOOTSTRAP.format(revision=revision).encode())
        for src in files:
            emit(src.relative_to(ROOT).as_posix(), src.read_bytes())
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    if len(sys.argv) != 1:
        sys.exit("Run python3 build.py from spark-qual")
    dest = ROOT / "SparkQual.pyz"
    print(build(dest, source_revision()), dest)
