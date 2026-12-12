"""mcp-cost: the proxy's ttlMs and tool-scope rewriting, the task build and the verifier."""

import json
import subprocess
import sys
import tomllib

import mcp_cost
import pytest
from conftest import ROOT, load_module

proxy = load_module("mcp_proxy_server", ROOT / "sidecars/mcp-proxy/server.py")
TOOLS = {"tools": [{"name": "listObservations"}, {"name": "getPrompt"}], "ttlMs": 0, "cacheScope": "private"}


def response(result: dict, sse: bool) -> tuple[bytes, str]:
    text = json.dumps({"jsonrpc": "2.0", "id": 1, "result": result})
    return (f"event: message\ndata: {text}\n\n".encode(), "text/event-stream") if sse else (text.encode(), "application/json")


def result_of(body: bytes, sse: bool) -> dict:
    text = body.decode()
    return json.loads(text.split("data: ", 1)[1].split("\n")[0] if sse else text)["result"]


@pytest.mark.parametrize("sse", [True, False])
def test_ttl_is_replaced_only_where_the_server_sent_one(sse):
    body, content_type = response(TOOLS, sse)
    out, notes = proxy.rewrite_body(body, content_type, {1: "tools/list"}, 3_600_000, None)
    assert result_of(out, sse) == {**TOOLS, "ttlMs": 3_600_000}
    assert notes == [{"id": 1, "tools": 2, "ttl_upstream": 0, "ttl_sent": 3_600_000}]
    # No override: the server's value passes through.
    out, notes = proxy.rewrite_body(body, content_type, {1: "tools/list"}, None, None)
    assert result_of(out, sse)["ttlMs"] == 0 and notes[0]["ttl_sent"] == 0
    # A client on an older protocol version gets no ttlMs from the server, and none is added.
    legacy, content_type = response({"tools": TOOLS["tools"]}, sse)
    out, notes = proxy.rewrite_body(legacy, content_type, {1: "tools/list"}, 3_600_000, None)
    assert "ttlMs" not in result_of(out, sse) and "ttl_sent" not in notes[0]


def test_ttl_of_a_resource_read_is_left_alone():
    body, content_type = response({"contents": [], "ttlMs": 0}, False)
    out, _ = proxy.rewrite_body(body, content_type, {1: "resources/read"}, 3_600_000, None)
    assert result_of(out, False)["ttlMs"] == 0


def test_tool_scope_filters_the_list():
    body, content_type = response(TOOLS, True)
    out, notes = proxy.rewrite_body(body, content_type, {1: "tools/list"}, None, {"listObservations"})
    assert [t["name"] for t in result_of(out, True)["tools"]] == ["listObservations"]
    assert notes[0]["tools"] == 1


def test_a_body_that_is_not_json_passes_through():
    assert proxy.rewrite_body(b"<html>", "text/html", {}, 5, None) == (b"<html>", [])
    assert proxy.rewrite_body(b"{broken", "application/json", {}, 5, None) == (b"{broken", [])


def test_placeholder_credentials_only():
    import base64

    assert proxy.is_placeholder("Basic " + base64.b64encode(b"pk-lf-sandbox:sk-lf-sandbox").decode())
    assert proxy.is_placeholder("Bearer sk-lf-sandbox")
    assert not proxy.is_placeholder("Basic " + base64.b64encode(b"pk-lf-real:sk-lf-real").decode())
    assert not proxy.is_placeholder(None)


def test_summary_counts_list_fetches_and_tool_calls():
    entries = [
        {"method": "initialize", "status": 200, "response_bytes": 10, "protocol": "2026-07-28"},
        {"method": "tools/list", "status": 200, "response_bytes": 500, "tools": 8, "ttl_upstream": 0, "ttl_sent": 60000,
         "protocol": "2026-07-28"},
        {"method": "tools/call:queryMetrics", "status": 200, "response_bytes": 90, "content_bytes": 70, "is_error": False},
        {"method": "tools/call:queryMetrics", "status": 200, "response_bytes": 40, "content_bytes": 20, "is_error": True},
        {"method": "tools/list", "status": 200, "response_bytes": 500, "tools": 8, "ttl_upstream": 0, "ttl_sent": 60000},
    ]
    summary = proxy.summarize(entries)
    assert summary["tool_calls"] == 2 and summary["tool_call_errors"] == 1 and summary["tool_result_bytes"] == 90
    assert summary["tools_list_requests"] == 2 and summary["tools_list_bytes"] == 1000
    assert summary["ttl_ms_upstream"] == [0] and summary["ttl_ms_sent"] == [60000]
    assert summary["protocol_versions"] == ["2026-07-28"] and summary["tools"] == {"queryMetrics": 2}


def test_catalog_matches_the_pinned_benchmark():
    catalog = mcp_cost.catalog()
    assert catalog["source"]["commit"] == mcp_cost.pin()["commit"]
    assert len(catalog["items"]) == 20 and len({i["metadata"]["slug"] for i in catalog["items"]}) == 20
    for item in catalog["items"]:
        assert catalog["fixture"]["from"] in item["input"]["prompt"]
        assert set(item["expected_output"]) == {"required", "answer"}
    assert "Attribution-NonCommercial-ShareAlike 4.0" in (mcp_cost.SUITE_DIR / "LICENSE").read_text()


def test_build_bakes_the_variant_and_keeps_the_answer_out_of_the_agent_container(tmp_path):
    assert mcp_cost.build_suite(tmp_path, 3_600_000, "bench") == 20
    task = tmp_path / "mcp-cost" / "no-connection-spend"
    config = tomllib.loads((task / "task.toml").read_text())
    assert config["task"]["name"] == "agent-testing/mcp-cost-no-connection-spend"
    compose = (task / "environment/docker-compose.yaml").read_text()
    assert 'MCP_TTL_MS: "3600000"' in compose and "listObservations" in compose
    answer = json.dumps(json.loads((task / "tests/expected.json").read_text())["expected_output"]["answer"])
    for path in (task / "environment").rglob("*"):
        if path.is_file():
            assert answer not in path.read_text(errors="ignore"), path
    mcp_cost.build_suite(tmp_path, None, "all")
    compose = (task / "environment/docker-compose.yaml").read_text()
    assert 'MCP_TTL_MS: ""' in compose and 'MCP_TOOLS: ""' in compose


@pytest.mark.parametrize("right", [True, False])
def test_verifier_scores_with_the_benchmark_scorer(tmp_path, right):
    mcp_cost.build_suite(tmp_path, None, "bench")
    tests = tmp_path / "mcp-cost" / "no-connection-spend" / "tests"
    answer = dict(json.loads((tests / "expected.json").read_text())["expected_output"]["answer"], note="")
    if not right:
        answer["conversations"] += 1
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "claude-code.txt").write_text(json.dumps({"type": "result", "result": "Here it is:\n" + json.dumps(answer)}) + "\n")
    out = tmp_path / "out"
    env = {"CHECK_AGENT_LOGS": str(logs), "CHECK_OUT": str(out), "CHECK_TESTS": str(tests), "PATH": "/usr/bin:/bin"}
    subprocess.run([sys.executable, str(tests / "verify.py")], env=env, check=True, capture_output=True)
    reward = json.loads((out / "reward.json").read_text())
    assert reward["answer_parsed"] == 1 and reward["correct"] == int(right)
    assert json.loads((out / "details.json").read_text())["categorical"]["mcp_ttl_ms"] == "none"
