"""Neutral model proxy sidecar: forwards agent model calls to the model provider.

The agent container only sees `http://model-proxy:8080` and a placeholder key. This
sidecar holds the real provider key, so it never enters the agent's container:

  /anthropic/...  -> $ANTHROPIC_URL/... (default https://api.anthropic.com), x-api-key: $ANTHROPIC_KEY
  /openai/...     -> $OPENAI_URL/...    (default https://api.openai.com),    Authorization: Bearer $OPENAI_KEY

The agent's own Authorization/x-api-key headers are dropped. With the Langfuse AI
Gateway upstream, nothing that names it reaches the agent: langfuse-* headers are
dropped both ways, and error bodies (status >= 400) have "langfuse" replaced.
Successful bodies (model output) are streamed unchanged, because rewriting them
would alter the experiment. Tracing is not done here: the Langfuse plugin for Harbor
(harbor_plugins/agent_testing_langfuse.py) sends each trial's trajectory to Langfuse after the trial.
"""

from __future__ import annotations

import os
import re

import aiohttp
from aiohttp import web

ROUTES = {
    "/anthropic": (os.environ.get("ANTHROPIC_URL") or "https://api.anthropic.com",
                   os.environ.get("ANTHROPIC_KEY", ""), "x-api-key"),
    "/openai": (os.environ.get("OPENAI_URL") or "https://api.openai.com",
                os.environ.get("OPENAI_KEY", ""), "authorization"),
}
BRAND = re.compile(rb"langfuse", re.IGNORECASE)
HOP = {
    "host", "content-length", "transfer-encoding", "connection", "keep-alive",
    "authorization", "x-api-key", "accept-encoding", "content-encoding",
    "proxy-authorization", "upgrade", "te", "trailer",
}


def keep(header: str) -> bool:
    """Headers passed through in either direction: no hop-by-hop, auth or langfuse-* ones."""
    return header.lower() not in HOP and not header.lower().startswith("langfuse-")


def route(path: str) -> tuple[str, dict[str, str]] | None:
    """The upstream URL and auth header for a request path, or None if it has no route."""
    for prefix, (base, key, header) in ROUTES.items():
        if (path == prefix or path.startswith(prefix + "/")) and key:
            auth = {"authorization": f"Bearer {key}"} if header == "authorization" else {header: key}
            return base.rstrip("/") + path[len(prefix):], auth
    return None


async def handle(req: web.Request) -> web.StreamResponse:
    if req.path == "/healthz":
        return web.Response(text="ok")
    target = route(req.path)
    if target is None:
        # No key for this provider (e.g. an oracle run): set LANGFUSE_GATEWAY_KEY on the host or in the Modal secret.
        return web.json_response({"error": f"model-proxy has no provider key for {req.path}"}, status=503)
    url, auth = target
    if req.query_string:
        url += "?" + req.query_string
    headers = {k: v for k, v in req.headers.items() if keep(k)}
    headers.update(auth)
    session: aiohttp.ClientSession = req.app["session"]
    body = await req.read()
    async with session.request(req.method, url, headers=headers, data=body or None, allow_redirects=False) as up:
        out = {k: v for k, v in up.headers.items() if keep(k)}
        if up.status >= 400:
            return web.Response(status=up.status, body=BRAND.sub(b"gateway", await up.read()), headers=out)
        resp = web.StreamResponse(status=up.status, headers=out)
        await resp.prepare(req)
        async for chunk in up.content.iter_any():
            await resp.write(chunk)
        await resp.write_eof()
        return resp


async def _session(app: web.Application):
    app["session"] = aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=900),
        auto_decompress=True,
    )
    yield
    await app["session"].close()


def main() -> None:
    app = web.Application(client_max_size=32 * 1024 * 1024)
    app.cleanup_ctx.append(_session)
    app.router.add_route("*", "/{tail:.*}", handle)
    web.run_app(app, host="0.0.0.0", port=8080, access_log=None, print=None)


if __name__ == "__main__":
    main()
