"""mcp-proxy: the live Langfuse MCP server of one seeded project, with caching hints we control.

The agent reaches ``http://langfuse:3000/api/public/mcp`` with placeholder keys. Each
request is forwarded to the real MCP server (UPSTREAM_BASE_URL, default Langfuse
Cloud) with the keys of the seeded project, so every variant queries the same data
through the same backend. On the way back the proxy can change two things:

  MCP_TTL_MS     replace ``ttlMs`` on cacheable results (tools/list, resources/list, ...)
                 that the server sent one on. Empty: pass the server's value through.
                 This stands in for an unmerged server change to the caching hint
                 (MCP 2026-07-28, "Caching"): a client that honors it may reuse the
                 tool list for that long instead of fetching it again.
  MCP_TOOLS      comma-separated tool names the agent may see and call. Empty: all.

Every JSON-RPC message is appended to ``/harness/out/mcp_calls.jsonl`` with its sizes,
protocol version and the ``ttlMs`` received and sent. ``python server.py collect`` (a
Harbor collect hook) turns that log into ``/harness/out/mcp.json`` for the verifier.

Credentials (this container only): UPSTREAM_PUBLIC_KEY / UPSTREAM_SECRET_KEY, a key
of the seeded project, or an organization key plus UPSTREAM_PROJECT_ID.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
from pathlib import Path

OUT = Path(os.environ.get("HARNESS_OUT", "/harness/out"))
CALLS = OUT / "mcp_calls.jsonl"
PORT = int(os.environ.get("PORT", "3000"))
MCP_PATH = "/api/public/mcp"
PLACEHOLDER = (os.environ.get("PLACEHOLDER_PUBLIC_KEY", "pk-lf-sandbox"),
               os.environ.get("PLACEHOLDER_SECRET_KEY", "sk-lf-sandbox"))
HOP = {
    "host", "content-length", "transfer-encoding", "connection", "keep-alive",
    "authorization", "accept-encoding", "content-encoding", "proxy-authorization",
    "upgrade", "te", "trailer", "langfuse-project-id",
}
# Results whose ttlMs is a statement about a list (or the server), not about one resource's content.
TTL_METHODS = {"tools/list", "prompts/list", "resources/list", "resources/templates/list", "server/discover"}
UNKNOWN_TOOL = -32602  # JSON-RPC invalid params: how the server answers a tool it does not offer


def ttl_override() -> int | None:
    value = os.environ.get("MCP_TTL_MS", "").strip()
    return int(value) if value else None


def tool_scope() -> set[str] | None:
    names = {n.strip() for n in os.environ.get("MCP_TOOLS", "").split(",") if n.strip()}
    return names or None


def is_placeholder(header: str | None) -> bool:
    if not header:
        return False
    if header == f"Bearer {PLACEHOLDER[1]}":
        return True
    if header.startswith("Basic "):
        try:
            user, _, password = base64.b64decode(header[6:]).decode().partition(":")
        except ValueError:
            return False
        return (user, password) == PLACEHOLDER
    return False


def messages(payload) -> list[dict]:
    return [m for m in (payload if isinstance(payload, list) else [payload]) if isinstance(m, dict)]


def parse_request(body: bytes) -> list[dict]:
    try:
        return messages(json.loads(body))
    except ValueError:
        return []


def rewrite_message(message: dict, method: str | None, ttl: int | None, scope: set[str] | None) -> dict:
    """Apply the TTL and tool scope to one JSON-RPC response. Returns what was seen and sent."""
    seen: dict = {}
    result = message.get("result")
    if not isinstance(result, dict):
        return seen
    if method == "tools/list" and isinstance(result.get("tools"), list):
        if scope is not None:
            result["tools"] = [t for t in result["tools"] if isinstance(t, dict) and t.get("name") in scope]
        seen["tools"] = len(result["tools"])
    if "ttlMs" in result:
        seen["ttl_upstream"] = result["ttlMs"]
        if ttl is not None and method in TTL_METHODS:
            result["ttlMs"] = ttl
        seen["ttl_sent"] = result["ttlMs"]
    if method and method.startswith("tools/call"):
        seen["is_error"] = bool(result.get("isError"))
        seen["content_bytes"] = len(json.dumps(result.get("content", ""), ensure_ascii=False).encode())
    return seen


def rewrite_body(body: bytes, content_type: str, methods: dict, ttl: int | None, scope: set[str] | None):
    """Rewrite a JSON or SSE response body. ``methods`` maps request id -> method.

    Returns (body, per-message notes). A body that is neither is returned unchanged.
    """
    notes: list[dict] = []

    def apply(text: str) -> str:
        payload = json.loads(text)
        for message in messages(payload):
            note = rewrite_message(message, methods.get(message.get("id")), ttl, scope)
            if "error" in message:
                note["rpc_error"] = (message["error"] or {}).get("code")
            notes.append({"id": message.get("id"), **note})
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    try:
        if "text/event-stream" in content_type:
            lines = body.decode().split("\n")
            for i, line in enumerate(lines):
                if line.startswith("data:") and line[5:].strip().startswith(("{", "[")):
                    lines[i] = "data: " + apply(line[5:].strip())
            return "\n".join(lines).encode(), notes
        if "json" in content_type and body.strip():
            return apply(body.decode()).encode(), notes
    except (ValueError, UnicodeDecodeError):
        return body, []
    return body, notes


def describe(message: dict) -> str:
    method = str(message.get("method", ""))
    if method == "tools/call":
        return "tools/call:" + str((message.get("params") or {}).get("name", ""))
    return method


def protocol_version(headers, requests: list[dict]) -> str:
    if version := headers.get("MCP-Protocol-Version"):
        return version
    for message in requests:
        params = message.get("params") or {}
        meta = params.get("_meta") or {}
        if version := params.get("protocolVersion") or meta.get("io.modelcontextprotocol/protocolVersion"):
            return str(version)
    return ""


def make_app():
    import aiohttp
    from aiohttp import web

    upstream = os.environ.get("UPSTREAM_BASE_URL", "https://cloud.langfuse.com").rstrip("/")
    public_key, secret_key = os.environ.get("UPSTREAM_PUBLIC_KEY", ""), os.environ.get("UPSTREAM_SECRET_KEY", "")
    project_id = os.environ.get("UPSTREAM_PROJECT_ID", "")
    auth = "Basic " + base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
    ttl, scope = ttl_override(), tool_scope()
    OUT.mkdir(parents=True, exist_ok=True)

    def log(entry: dict) -> None:
        with CALLS.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    async def handle(req: web.Request) -> web.StreamResponse:
        if req.path == "/healthz":
            if public_key and secret_key:
                return web.Response(text="ok")
            return web.Response(status=503, text="UPSTREAM_PUBLIC_KEY / UPSTREAM_SECRET_KEY are not set")
        if not req.path.startswith(MCP_PATH):
            return web.json_response({"message": "This sandbox serves the Langfuse MCP endpoint only."}, status=404)
        if not is_placeholder(req.headers.get("Authorization")):
            return web.json_response(
                {"message": "Invalid credentials. Confirm that you've configured the correct host."}, status=401)
        body = await req.read()
        requests = parse_request(body) if body else []
        methods = {m.get("id"): describe(m) for m in requests if "id" in m and "method" in m}
        base = {"ts": time.time(), "http": req.method, "protocol": protocol_version(req.headers, requests),
                "ua": req.headers.get("User-Agent", ""), "request_bytes": len(body)}
        started = time.monotonic()

        blocked = [m for m in requests if scope is not None and m.get("method") == "tools/call"
                   and (m.get("params") or {}).get("name") not in scope]
        if blocked:
            # Out-of-scope tools do not exist for this agent; answer as the server does for an unknown tool.
            errors = [{"jsonrpc": "2.0", "id": m.get("id"),
                       "error": {"code": UNKNOWN_TOOL, "message": f"Unknown tool: {(m.get('params') or {}).get('name')}"}}
                      for m in blocked]
            payload = json.dumps(errors if isinstance(json.loads(body), list) else errors[0]).encode()
            for m in blocked:
                log({**base, "method": describe(m), "status": 200, "ms": 0, "response_bytes": len(payload),
                     "rpc_error": UNKNOWN_TOOL, "blocked": True})
            return web.Response(body=payload, content_type="application/json")

        headers = {k: v for k, v in req.headers.items() if k.lower() not in HOP}
        headers["Authorization"] = auth
        if project_id:
            headers["langfuse-project-id"] = project_id
        try:
            async with req.app["session"].request(
                req.method, upstream + req.path_qs, headers=headers, data=body or None, allow_redirects=False,
            ) as up:
                raw = await up.read()
                content_type = up.headers.get("Content-Type", "")
                out, notes = rewrite_body(raw, content_type, methods, ttl, scope)
                out_headers = {k: v for k, v in up.headers.items() if k.lower() not in HOP}
                ms = round((time.monotonic() - started) * 1000)
                by_id = {n.get("id"): n for n in notes}
                for m in requests or [{}]:
                    note = dict(by_id.get(m.get("id"), {}))
                    note.pop("id", None)
                    log({**base, "method": describe(m), "status": up.status, "ms": ms,
                         "response_bytes": len(out), "upstream_bytes": len(raw), **note})
                return web.Response(status=up.status, body=out, headers=out_headers)
        except (TimeoutError, aiohttp.ClientError) as exc:
            for m in requests or [{}]:
                log({**base, "method": describe(m), "status": 502, "ms": round((time.monotonic() - started) * 1000),
                     "response_bytes": 0})
            return web.json_response({"message": f"Upstream error: {type(exc).__name__}"}, status=502)

    async def session(app: web.Application):
        app["session"] = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=900), auto_decompress=True, trust_env=True)
        yield
        await app["session"].close()

    app = web.Application(client_max_size=32 * 1024 * 1024)
    app.cleanup_ctx.append(session)
    app.router.add_route("*", "/{tail:.*}", handle)
    return app


def summarize(entries: list[dict]) -> dict:
    """What the agent's MCP client did, from the call log."""
    calls = [e for e in entries if e.get("method", "").startswith("tools/call:")]
    lists = [e for e in entries if e.get("method") == "tools/list"]
    by_tool: dict[str, int] = {}
    for e in calls:
        name = e["method"].split(":", 1)[1]
        by_tool[name] = by_tool.get(name, 0) + 1
    ttl_sent = sorted({e["ttl_sent"] for e in entries if "ttl_sent" in e})
    ttl_upstream = sorted({e["ttl_upstream"] for e in entries if "ttl_upstream" in e})
    return {
        "requests": len(entries),
        "tool_calls": len(calls),
        "tool_call_errors": sum(1 for e in calls if e.get("status", 0) >= 400 or e.get("is_error")
                                or e.get("rpc_error") is not None),
        "tool_result_bytes": sum(e.get("content_bytes", 0) for e in calls),
        "tools_list_requests": len(lists),
        "tools_list_bytes": sum(e.get("response_bytes", 0) for e in lists),
        "tools_listed": max((e.get("tools", 0) for e in lists), default=0),
        "response_bytes": sum(e.get("response_bytes", 0) for e in entries),
        "rate_limited": sum(1 for e in entries if e.get("status") == 429),
        "protocol_versions": sorted({e["protocol"] for e in entries if e.get("protocol")}),
        "ttl_ms_upstream": ttl_upstream,
        "ttl_ms_sent": ttl_sent,
        "methods": {m: sum(1 for e in entries if e.get("method") == m)
                    for m in sorted({e.get("method", "") for e in entries} - {""}) if not m.startswith("tools/call:")},
        "tools": dict(sorted(by_tool.items())),
        "user_agents": sorted({e["ua"] for e in entries if e.get("ua")}),
    }


def collect() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    entries = [json.loads(line) for line in CALLS.read_text().splitlines()] if CALLS.exists() else []
    result = {"ok": True, **summarize(entries),
              "config": {"ttl_ms": ttl_override(), "tools": sorted(tool_scope() or [])}}
    (OUT / "mcp.json").write_text(json.dumps(result, indent=1))
    return 0


def serve() -> None:
    from aiohttp import web

    web.run_app(make_app(), host="0.0.0.0", port=PORT, access_log=None, print=None)


if __name__ == "__main__":
    sys.exit(collect() if sys.argv[1:] == ["collect"] else serve())
