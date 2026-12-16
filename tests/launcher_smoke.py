"""Offline launcher and CUDA socket checks. Run with Python 3.11+ on the client."""
import asyncio
import contextlib
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def deployments():
    loader = SourceFileLoader("launcher", str(ROOT / "labctl"))
    launcher = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(launcher)
    calls = []

    def remote(index, command, *args, **kwargs):
        assert index == 0
        calls.append((command, *args))
        if command == "app":
            assert args[0] == "deploy"
            result = json.dumps({args[1]: {"name": args[1]}})
            return subprocess.CompletedProcess([], 0, stdout=result)
        assert command == "install-guest-tools"

    with patch.object(launcher, "remote", remote):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            launcher.main(["deploy", "all"])
        nodes = json.loads(output.getvalue())
        assert len(nodes) == 2 and all(n["guest_tools_verified"] for n in nodes.values())
        assert len(calls) == 4
        for name in nodes:
            assert calls.index(("app", "deploy", name)) < calls.index(("install-guest-tools", name))
        calls.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            launcher.main(["install-guest-tools", "node-arm-01"])
        assert calls == [("install-guest-tools", "node-arm-01")]
    print("Launcher verified deployment order, JSON results and standalone guest installation")
    with patch.object(launcher, "remote") as remote_call, patch.object(launcher, "run") as fallback:
        launcher.main(["readiness"])
        remote_call.assert_called_once_with(0, "app", "readiness", stderr=subprocess.PIPE)
        fallback.assert_not_called()
        for code, detail in ((2, b"invalid choice: 'readiness'"), (1, b"HTTP 404 readiness: Not Found")):
            remote_call.side_effect = subprocess.CalledProcessError(code, ["ssh"], stderr=detail)
            launcher.main(["readiness"])
            assert fallback.call_args.kwargs["input"] == (ROOT / "src/lab/readiness.py").read_bytes()
        assert fallback.call_count == 2
        remote_call.side_effect = subprocess.CalledProcessError(1, ["ssh"], stderr=b"HTTP 403 readiness:")
        with patch.object(sys, "stderr", io.TextIOWrapper(io.BytesIO())):
            try:
                launcher.main(["readiness"])
                raise AssertionError("An authorization failure must stop the probe")
            except subprocess.CalledProcessError:
                pass
        assert fallback.call_count == 2
    print("Launcher uses the read-only compatibility probe only for older controllers")


async def sockets(home):
    lab = home / "ipmi-emulator"
    runtime = lab / "state/run"
    for path in (runtime, lab / "config", lab / "source/scripts", lab / "logs", home / "bin"):
        path.mkdir(parents=True)
    (lab / "config/node.env").write_text("INDEX=0\n")
    for exe in (lab / "source/scripts/compose", home / "bin/docker"):
        exe.write_text(
            '#!/bin/bash\necho "${LABNET_MODE:-default} $*" >> "$HOME/calls"\n'
            'if [[ $1 == ps ]]; then printf "%064d\\n" 1; else echo fixture; fi\n'
        )
        exe.chmod(0o755)
    env = dict(os.environ, HOME=str(home), PATH=str(home / "bin") + ":" + os.environ["PATH"])
    os.environ.update(IPMILAB_CUDA="1", IPMILAB_STATE=str(lab / "state"))
    sys.path.insert(0, str(ROOT / "deploy/accelerators"))
    import cuda_worker
    import protocol
    import worker

    async def action(command):
        proc = await asyncio.create_subprocess_exec(str(ROOT / "scripts/remote"), command, env=env,
                                                    stdout=subprocess.DEVNULL)
        assert await asyncio.wait_for(proc.wait(), 5) == 0

    await action("up")
    assert (home / "calls").read_text().splitlines() == [
        "default up -d --wait --wait-timeout 180 labnet",
        "default ps -q labnet",
        f"container:{1:064d} up -d --wait --wait-timeout 180",
    ]
    print("Launcher resolved the shared network before starting VM containers")
    sock = runtime / "cuda.sock"
    assert not await worker.cuda_ready()
    with socket.socket(socket.AF_UNIX) as client:
        client.bind(str(sock))
    assert sock.is_socket() and not await worker.cuda_ready()
    task = asyncio.create_task(protocol.serve("cuda.sock", cuda_worker.run))
    await action("cuda-up")
    assert (await worker.handle({"op": "status"}))["cuda"]
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    for command in ("cuda-down", "down"):
        if not sock.exists():
            with socket.socket(socket.AF_UNIX) as client:
                client.bind(str(sock))
        assert not await worker.cuda_ready()
        await action(command)
        assert not sock.exists()
    sock.write_text("unrelated")
    await action("cuda-down")
    assert sock.read_text() == "unrelated"
    assert "down --timeout 40" in (home / "calls").read_text()
    print("CUDA worker verified readiness, stale socket rejection and selective cleanup")


if __name__ == "__main__":
    deployments()
    # Keep Unix socket paths below the Darwin and Linux length limits.
    with tempfile.TemporaryDirectory(dir="/tmp") as temp:
        asyncio.run(sockets(Path(temp)))
