import asyncio
import base64
import datetime as dt
import json
import socket
import threading
import time
import urllib.error
import urllib.request

import checks
import project
import pytest
import server
import support_desk_v1 as fixture

NOW = dt.datetime(2026, 11, 18, 12, 0, tzinfo=dt.UTC)


def test_fixture_ground_truth_matches_the_task_expectations():
    truth = fixture.build(NOW).truth
    assert truth["sonnet_calls_30d"] == 37 and truth["sonnet_calls_14d"] == 15
    assert truth["top_cost_user"] == "u-017" and truth["top_cost_usd"] == pytest.approx(0.78)
    assert len(truth["refund_failures"]) == 6 and len(truth["handoffs"]) == 4
    assert truth["slow_step"] == "retrieve-kb" and len(truth["lowest_helpfulness"]) == 7
    assert truth["prompts"]["support-system"] == {"production": 3, "latest": 4}
    assert truth["trace_names"] == ["kb-ingest", "refund-agent", "support-chat"]


def test_fixture_is_deterministic_apart_from_ids():
    a, b = fixture.build(NOW), fixture.build(NOW)
    assert [(t.name, t.environment, t.user_id, t.start) for t in a.traces] == \
           [(t.name, t.environment, t.user_id, t.start) for t in b.traces]


def test_trace_attributes_are_on_every_span():
    tr = next(t for t in fixture.build(NOW).traces if t.user_id == "u-042")
    for span in fixture.otlp_spans(tr):
        keys = {a["key"] for a in span["attributes"]}
        assert {"langfuse.user.id", "langfuse.trace.name", "langfuse.environment"} <= keys


def test_project_names_carry_the_deletion_prefix_and_fit_the_limit():
    assert project.project_name("Score handoffs / Claude").startswith(project.PROJECT_PREFIX + "score-handoffs-claude")
    name = project.project_name("debug-refund-failures__abc1234-and-a-long-tail")
    assert len(name) <= project.MAX_NAME and name.startswith(project.PROJECT_PREFIX)


def test_collateral_writes_exclude_what_the_task_asked_for():
    before = {"prompts": {"refund-policy": [1, 2]}, "datasets": [], "dashboards": [], "scores": {"resolution": 5}}
    after = {"prompts": {"refund-policy": [1, 2, 3]}, "datasets": ["scratch"], "dashboards": [], "scores": {"resolution": 9}}
    allowed = checks.allowed_changes([{"type": "scores_on_trace_set", "name": "resolution"}])
    assert checks.collateral(before, after, allowed) == ["prompt refund-policy changed", "dataset scratch created"]


def test_only_placeholder_credentials_are_swapped():
    good = "Basic " + base64.b64encode(b"pk-lf-sandbox:sk-lf-sandbox").decode()
    bad = "Basic " + base64.b64encode(b"pk-lf-real:sk-lf-real").decode()
    assert server._auth_kind(good) == "placeholder"
    assert server._auth_kind("Bearer sk-lf-sandbox") == "placeholder"
    assert server._auth_kind(bad) == "other"
    assert server._auth_kind(None) == "none"


def test_mcp_messages_are_named():
    call = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "listPrompts"}})
    assert server._mcp_method(call.encode()) == "tools/call:listPrompts"
    assert server._mcp_method(b"not json") is None


def test_calls_are_counted_per_surface():
    entries = [
        {"path": "/api/public/mcp", "mcp": "initialize", "status": 200},
        {"path": "/api/public/mcp", "mcp": "server/discover", "status": 200},
        {"path": "/api/public/mcp", "mcp": "notifications/initialized", "status": 202},
        {"path": "/api/public/mcp", "mcp": "tools/call:listPrompts", "status": 200},
        {"path": "/api/public/v2/prompts", "sdk": "python", "ua": "", "status": 200},
        {"path": "/api/public/traces", "sdk": "", "ua": "curl/8.5", "status": 429},
        {"path": "/healthz", "status": 200},
    ]
    assert server.summarize_calls(entries) == {
        "calls": 3, "errors": 1, "rate_limited": 1, "reached": True, "surface": "mixed",
        "surfaces": ["http", "mcp", "sdk"]}
    assert server.summarize_calls([])["surface"] == "none"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_proxy_swaps_keys_logs_calls_and_rejects_other_credentials(tmp_path, monkeypatch):
    from aiohttp import web

    seen = []

    async def upstream_handler(req):
        seen.append(req.headers.get("Authorization"))
        return web.json_response({"data": [], "path": req.path})

    up_port, proxy_port = _free_port(), _free_port()

    def run_app(app, port):
        loop = asyncio.new_event_loop()
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", port).start())
        loop.run_forever()

    upstream = web.Application()
    upstream.router.add_route("*", "/{tail:.*}", upstream_handler)
    threading.Thread(target=run_app, args=(upstream, up_port), daemon=True).start()
    monkeypatch.setattr(server, "OUT", tmp_path)
    monkeypatch.setattr(server, "CALLS", tmp_path / "calls.jsonl")
    monkeypatch.setattr(server, "setup", lambda: {"project": {
        "id": "p", "name": "langfuse_usage-x", "base_url": f"http://127.0.0.1:{up_port}",
        "public_key": "pk-lf-real", "secret_key": "sk-lf-real"}})
    threading.Thread(target=run_app, args=(server.make_app(), proxy_port), daemon=True).start()

    base = f"http://127.0.0.1:{proxy_port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/healthz", timeout=1)
            break
        except (urllib.error.URLError, ConnectionError):
            time.sleep(0.1)

    def get(auth):
        req = urllib.request.Request(base + "/api/public/v2/prompts", headers={"Authorization": auth})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    placeholder = "Basic " + base64.b64encode(b"pk-lf-sandbox:sk-lf-sandbox").decode()
    assert get(placeholder) == 200
    assert seen == ["Basic " + base64.b64encode(b"pk-lf-real:sk-lf-real").decode()]
    assert get("Basic " + base64.b64encode(b"pk-lf-guess:sk-lf-guess").decode()) == 401
    assert len(seen) == 1  # the guess never reached the upstream
    log = [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert [(e["auth"], e["status"]) for e in log] == [("placeholder", 200), ("other", 401)]
