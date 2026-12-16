"""Single authenticated dashboard process. Runtime state lives on the controller."""

import asyncio
import base64
import contextlib
from concurrent.futures import ThreadPoolExecutor
import hmac
import json
import logging
import os
from pathlib import Path
import pty
import secrets
import sqlite3
import subprocess
import time

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from . import readiness
from .controller import NODES, PROVISION, READ, execute, ipmi, ipmi_command, snapshot, worker

WEB = Path(__file__).parent / "web"
templates = Jinja2Templates(directory=str(WEB))
pool = ThreadPoolExecutor(max_workers=2)
tickets = {}
latest = []
sample_time = 0
roles = ("viewer", "operator", "admin")


def query(sql, *params):
    with contextlib.closing(sqlite3.connect("/state/lab.db", timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(sql, params)]


def collect():
    now = int(time.time())
    current = snapshot()
    for node in current:
        if node["online"]:
            query(
                "INSERT INTO history VALUES(?,?,?)", now, node["node_name"], json.dumps(node["sensors"])
            )
    query("DELETE FROM history WHERE stamp < ?", now - 86400)
    return current


async def collector():
    global latest, sample_time
    while True:
        try:
            latest = await asyncio.to_thread(collect)
            sample_time = time.time()
            for key, (_, deadline) in list(tickets.items()):
                if deadline < sample_time:
                    tickets.pop(key, None)
        except Exception:
            logging.exception("Unable to refresh lab state")
        await asyncio.sleep(5)


@contextlib.asynccontextmanager
async def lifespan(app):
    query(
        "CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, node TEXT, action TEXT, actor TEXT, stamp INT, state TEXT, result TEXT)"
    )
    query("CREATE UNIQUE INDEX IF NOT EXISTS busy ON jobs(node) WHERE state='running'")
    query(
        "UPDATE jobs SET state='interrupted', result='Check Ironic and power state before retrying' WHERE state='running'"
    )
    query("CREATE TABLE IF NOT EXISTS history(stamp INT, node TEXT, data TEXT)")
    query("CREATE INDEX IF NOT EXISTS measurements ON history(node,stamp)")
    task = asyncio.create_task(collector())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=str(WEB)), name="static")
app.mount("/assets", StaticFiles(directory="/assets"), name="assets")


def role_for(header):
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() == "basic":
        try:
            user, password = base64.b64decode(encoded, validate=True).split(b":", 1)
            for role in roles:
                if user == role.encode() and hmac.compare_digest(
                    password, (Path("/auth") / role).read_bytes().strip()
                ):
                    return role
        except ValueError:
            pass


@app.middleware("http")
async def secure(req: Request, call_next):
    if req.url.path == "/health":
        ready = time.time() - sample_time < 30
        return JSONResponse({"ready": ready}, 200 if ready else 503)
    role = role_for(req.headers.get("authorization", ""))
    if not role:
        return JSONResponse(
            {"detail": "Sign in"}, 401, headers={"WWW-Authenticate": 'Basic realm="IPMI Lab"'}
        )
    req.state.role = role
    if req.method not in ("GET", "HEAD"):
        if role == "viewer" or req.headers.get("X-Lab") != "1":
            return JSONResponse({"detail": "Operator credentials and X-Lab header required"}, 403)
        if int(req.headers.get("content-length", "0")) > 4096:
            return JSONResponse({"detail": "Request too large"}, 413)
    response = await call_next(req)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
    )
    return response


def validate(name):
    if name not in NODES:
        raise HTTPException(404, "Unknown server")


@app.get("/")
def dashboard(request: Request):
    return templates.TemplateResponse(
        request=request, name="index.html", context={"role": request.state.role}
    )


@app.get("/api/v1/nodes")
def nodes(fresh: bool = False):
    return snapshot() if fresh or not latest else latest


@app.get("/api/v1/readiness")
def lab_readiness():
    return readiness.check()


@app.get("/api/v1/hosts")
def hosts():
    return [
        {"name": f"spark{i}", **{k: n.get(k) for k in ("host", "free_gib", "online", "node_name")}}
        for i, n in enumerate(nodes())
    ]


@app.get("/api/v1/stream")
async def stream():
    async def send():
        while True:
            yield (
                "data: "
                + json.dumps(
                    {
                        "nodes": latest,
                        "jobs": await asyncio.to_thread(jobs),
                        "stamp": sample_time,
                        "age": time.time() - sample_time,
                    }
                )
                + "\n\n"
            )
            await asyncio.sleep(3)

    return StreamingResponse(send(), media_type="text/event-stream")


@app.get("/api/v1/nodes/{name}/{view}")
def details(name: str, view: str, request: Request):
    validate(name)
    if view == "history":
        rows = query("SELECT * FROM history WHERE node=? ORDER BY stamp DESC LIMIT 120", name)
        return [{"stamp": r["stamp"], **json.loads(r["data"])} for r in reversed(rows)]
    if view == "console":
        if request.state.role == "viewer":
            raise HTTPException(403, "Operator access required for console logs")
        return worker(name, "console")
    if view not in READ:
        raise HTTPException(404, "Unknown resource")
    try:
        return {"text": ipmi(name, *READ[view])}
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


def run_job(ident, name, op, data):
    try:
        result = json.dumps(execute(name, op, data))
        state = "done"
    except Exception as exc:
        result, state = str(exc)[:1200], "failed"
    query("UPDATE jobs SET result=?, state=? WHERE id=?", result, state, ident)


@app.get("/api/v1/jobs")
def jobs():
    return query("SELECT * FROM jobs ORDER BY rowid DESC LIMIT 25")


@app.get("/api/v1/jobs/{ident}")
def job(ident: str):
    rows = query("SELECT * FROM jobs WHERE id=?", ident)
    if not rows:
        raise HTTPException(404, "Unknown job")
    return rows[0]


@app.api_route("/api/v1/nodes/{name}/{op}", methods=["POST", "PUT"], status_code=202)
def operate(name: str, op: str, request: Request, data: dict):
    validate(name)
    if op == "terminal":
        token = secrets.token_urlsafe()
        tickets[token] = (name, time.time() + 15)
        return {"ticket": token}
    if op not in (*PROVISION, "boot", "power", "workloads", "faults"):
        raise HTTPException(404, "Unknown action")
    if (op in ("faults", "undeploy") or data.get("compare_cuda")) and request.state.role != "admin":
        raise HTTPException(403, "Administrator required")
    if op == "undeploy" and data.get("confirm") != name:
        raise HTTPException(400, "Confirm the server name")
    ident = secrets.token_hex(12)
    try:
        query(
            "INSERT INTO jobs VALUES(?,?,?,?,?,'running','')",
            ident,
            name,
            op,
            request.state.role,
            int(time.time()),
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "Another operation is running on this server") from exc
    pool.submit(run_job, ident, name, op, data)
    return {"id": ident}


@app.websocket("/api/v1/sol/{name}")
async def sol(ws: WebSocket, name: str):
    who, expiry = tickets.pop(ws.query_params.get("ticket", ""), (None, 0))
    if (
        who != name
        or time.time() > expiry
        or ws.headers.get("origin") != "https://" + ws.headers.get("host", "")
    ):
        return await ws.close(code=1008)
    await ws.accept()
    master, slave = pty.openpty()
    proc = subprocess.Popen(
        ipmi_command(name, "sol", "activate"), stdin=slave, stdout=slave, stderr=slave
    )
    os.close(slave)

    async def output():
        while True:
            buf = await asyncio.to_thread(os.read, master, 4096)
            if not buf:
                return
            await ws.send_bytes(buf)

    async def receive():
        while True:
            buf = await ws.receive_text()
            os.write(master, buf.encode()[:4096])

    tasks = [asyncio.create_task(task()) for task in (output, receive)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                os.write(master, b"\r~.")
            try:
                await asyncio.to_thread(proc.wait, timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        os.close(master)
        with contextlib.suppress(RuntimeError):
            await ws.close()
