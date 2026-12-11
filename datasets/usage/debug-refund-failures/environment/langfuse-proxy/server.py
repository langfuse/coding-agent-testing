"""langfuse-proxy: a fresh, seeded Langfuse project for one usage trial.

Startup (``python server.py``): delete leftover usage projects, create this
trial's project with the organization key, seed the fixture (SEED_FIXTURE,
default support-desk-v1; ``none`` leaves the project empty) and snapshot it.
``/healthz`` answers 503 until that is done, so the agent starts only once the
project is ready.

Proxy: the agent reaches ``http://langfuse:3000`` with placeholder keys. A
request that carries the placeholder credentials is forwarded to the project with
its real keys. A request with other credentials gets a 401, as Langfuse would
answer it. Every request is appended to the call log.

Collect (``python server.py collect``, a Harbor collect hook that runs after the
agent container has stopped): run the task's state checks, snapshot again,
summarize the call log into ``/harness/out/usage.json``, then delete the project.

The organization key and the project keys stay in this container. Only
``/harness/out`` (results and the call log) is collected for the verifier.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import signal
import sys
import time
import traceback
from pathlib import Path

STATE = Path(os.environ.get("HARNESS_STATE", "/harness/state/state.json"))
OUT = Path(os.environ.get("HARNESS_OUT", "/harness/out"))
TASK = Path(os.environ.get("HARNESS_TASK", "/srv/task.json"))
CALLS = OUT / "calls.jsonl"
PORT = int(os.environ.get("PORT", "3000"))
PLACEHOLDER = (os.environ.get("PLACEHOLDER_PUBLIC_KEY", "pk-lf-sandbox"),
               os.environ.get("PLACEHOLDER_SECRET_KEY", "sk-lf-sandbox"))
HOP = {
    "host", "content-length", "transfer-encoding", "connection", "keep-alive",
    "authorization", "accept-encoding", "content-encoding", "proxy-authorization",
    "upgrade", "te", "trailer",
}
# MCP messages that set up a session rather than do work; they are not counted as calls.
MCP_HANDSHAKE = {"initialize", "server/discover", "tools/list", "prompts/list", "resources/list",
                 "resources/templates/list", "ping"}


def _trial() -> str:
    return re.sub(r"__env$", "", os.environ.get("TRIAL_ID", "")) or "local"


def _save_state(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE)


def _load_state() -> dict:
    return json.loads(STATE.read_text())


def _project(state: dict):
    from project import SandboxProject

    return SandboxProject(**state["project"])


def setup() -> dict:
    """Create and seed the trial's project. Blocking; runs once at startup."""
    import checks
    import project
    import seed

    removed = project.cleanup_stale()
    if removed:
        print(f"deleted {len(removed)} stale usage projects", flush=True)
    proj = project.create(_trial())
    state = {"project": proj.__dict__, "deleted": False, "started": time.time()}
    _save_state(state)  # saved before seeding, so a failed seed is still cleaned up
    print(f"created project {proj.name}", flush=True)
    if os.environ.get("SEED_FIXTURE", "support-desk-v1") == "none":
        truth = {}
    else:
        truth = seed.seed(proj)
        print(f"seeded {truth['observation_count']} observations and {truth['score_count']} scores", flush=True)
    with proj.client() as c:
        before = checks.snapshot(c)
    state.update(truth=truth, before=before, ready=time.time())
    _save_state(state)
    return state


def delete_project() -> None:
    import project

    try:
        state = _load_state()
    except (OSError, ValueError):
        return
    if state.get("deleted"):
        return
    project.delete(_project(state))
    state["deleted"] = True
    _save_state(state)
    print(f"deleted project {state['project']['name']}", flush=True)


# --------------------------------------------------------------------------- proxy


def _auth_kind(header: str | None) -> str:
    if not header:
        return "none"
    if header.startswith("Basic "):
        try:
            user, _, password = base64.b64decode(header[6:]).decode().partition(":")
        except ValueError:
            return "other"
        if (user, password) == PLACEHOLDER:
            return "placeholder"
    if header == f"Bearer {PLACEHOLDER[1]}":
        return "placeholder"
    return "other"


def _mcp_method(body: bytes) -> str | None:
    try:
        msg = json.loads(body)
    except ValueError:
        return None
    msgs = msg if isinstance(msg, list) else [msg]
    names = []
    for m in msgs:
        if not isinstance(m, dict) or "method" not in m:
            continue
        name = m["method"]
        if name == "tools/call":
            name += ":" + str((m.get("params") or {}).get("name", ""))
        names.append(name)
    return ",".join(names) or None


def make_app():
    import aiohttp
    from aiohttp import web

    app_state: dict = {"ready": False, "error": None, "auth": None, "upstream": None}
    OUT.mkdir(parents=True, exist_ok=True)

    def log_call(entry: dict) -> None:
        with CALLS.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    async def handle(req: web.Request) -> web.StreamResponse:
        if req.path == "/healthz":
            if app_state["ready"]:
                return web.Response(text="ok")
            return web.Response(status=503, text=app_state["error"] or "seeding")
        if not app_state["ready"]:
            return web.json_response({"message": "Service starting"}, status=503)
        body = await req.read()
        auth = _auth_kind(req.headers.get("Authorization"))
        started = time.monotonic()
        entry = {
            "ts": time.time(), "method": req.method, "path": req.path, "auth": auth,
            "ua": req.headers.get("User-Agent", ""), "sdk": req.headers.get("x-langfuse-sdk-name", ""),
            "mcp": _mcp_method(body) if req.path.startswith("/api/public/mcp") and body else None,
        }
        if auth == "other":
            entry.update(status=401, ms=0)
            log_call(entry)
            return web.json_response(
                {"message": "Invalid credentials. Confirm that you've configured the correct host."}, status=401)
        headers = {k: v for k, v in req.headers.items() if k.lower() not in HOP}
        if auth == "placeholder":
            headers["Authorization"] = app_state["auth"]
        status = 0
        try:
            async with req.app["session"].request(
                req.method, app_state["upstream"] + req.path_qs, headers=headers, data=body or None, allow_redirects=False,
            ) as up:
                status = up.status
                out_headers = {k: v for k, v in up.headers.items() if k.lower() not in HOP}
                resp = web.StreamResponse(status=up.status, headers=out_headers)
                await resp.prepare(req)
                async for chunk in up.content.iter_any():
                    await resp.write(chunk)
                await resp.write_eof()
                return resp
        except (TimeoutError, aiohttp.ClientError) as exc:
            status = 502
            return web.json_response({"message": f"Upstream error: {type(exc).__name__}"}, status=502)
        finally:
            entry.update(status=status, ms=round((time.monotonic() - started) * 1000))
            log_call(entry)

    async def startup(app: web.Application):
        app["session"] = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=900), auto_decompress=True)

        async def prepare():
            try:
                state = await asyncio.to_thread(setup)
                p = state["project"]
                app_state["upstream"] = p["base_url"].rstrip("/")
                app_state["auth"] = "Basic " + base64.b64encode(
                    f"{p['public_key']}:{p['secret_key']}".encode()).decode()
                app_state["ready"] = True
            except Exception as exc:  # noqa: BLE001 - reported through /healthz
                app_state["error"] = f"setup failed: {type(exc).__name__}: {exc}"
                print(app_state["error"], traceback.format_exc(), sep="\n", flush=True)
                # The collect hook runs in another process: leave the reason where it can report it.
                OUT.mkdir(parents=True, exist_ok=True)
                (OUT / "setup_error.txt").write_text(app_state["error"])
                await asyncio.to_thread(delete_project)

        app["prepare"] = asyncio.create_task(prepare())
        yield
        await app["session"].close()

    app = web.Application(client_max_size=32 * 1024 * 1024)
    app.cleanup_ctx.append(startup)
    app.router.add_route("*", "/{tail:.*}", handle)
    return app


def serve() -> None:
    from aiohttp import web

    def on_term(*_):
        try:
            delete_project()
        finally:
            os._exit(0)

    signal.signal(signal.SIGTERM, on_term)
    web.run_app(make_app(), host="0.0.0.0", port=PORT, access_log=None, print=None)


# --------------------------------------------------------------------------- collect


def summarize_calls(entries: list[dict]) -> dict:
    calls = []
    for e in entries:
        if not e["path"].startswith("/api/"):
            continue
        if e["path"].startswith("/api/public/mcp"):
            methods = [m for m in (e.get("mcp") or "").split(",") if m]
            if not methods or all(m in MCP_HANDSHAKE or m.startswith("notifications/") for m in methods):
                continue
            surface = "mcp"
        elif e.get("sdk"):
            surface = "sdk"
        elif "langfuse-cli" in e.get("ua", "").lower() or "@langfuse/cli" in e.get("ua", "").lower():
            surface = "cli"
        else:
            surface = "http"
        calls.append((surface, e))
    surfaces = {s for s, _ in calls}
    return {
        "calls": len(calls),
        "errors": sum(1 for _, e in calls if e["status"] >= 400),
        "rate_limited": sum(1 for _, e in calls if e["status"] == 429),
        "reached": any(e["status"] < 400 for _, e in calls),
        "surface": "none" if not surfaces else surfaces.pop() if len(surfaces) == 1 else "mixed",
        "surfaces": sorted({s for s, _ in calls}),
    }


def collect() -> int:
    import checks

    OUT.mkdir(parents=True, exist_ok=True)
    result: dict = {"ok": False}
    try:
        state = _load_state()
        if not state.get("ready"):
            raise RuntimeError("the project was never seeded")
        task = json.loads(TASK.read_text())
        with _project(state).client() as c:
            after = checks.snapshot(c)
            verdict = checks.evaluate_state(task.get("expected_output") or {}, state["truth"], c,
                                            before=state["before"], after=after)
        entries = [json.loads(line) for line in CALLS.read_text().splitlines()] if CALLS.exists() else []
        result = {"ok": True, **verdict, "calls": summarize_calls(entries), "project": state["project"]["name"]}
    except Exception as exc:  # noqa: BLE001 - the verifier reports it
        result["error"] = f"{type(exc).__name__}: {exc}"
        if (OUT / "setup_error.txt").exists():
            result["setup_error"] = (OUT / "setup_error.txt").read_text()
        print(traceback.format_exc(), flush=True)
    finally:
        try:
            delete_project()
            result["project_deleted"] = True
        except Exception as exc:  # noqa: BLE001 - leftovers are removed by the next startup's cleanup
            result["project_deleted"] = False
            result["delete_error"] = f"{type(exc).__name__}: {exc}"
        (OUT / "usage.json").write_text(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(collect() if sys.argv[1:] == ["collect"] else serve())
