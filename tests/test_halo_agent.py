"""Halo agent: the client against a fake Langfuse, usage and cost from its trace, and its place in mcp-cost."""

import asyncio
import json
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import halo_agent
import mcp_cost
import pytest
import run_suite

SCRIPT = run_suite.ROOT / "scripts/run_suite.py"
OPUS = "eu.anthropic.claude-opus-5-5"
ANSWER = 'Done.\n{"conversations": 3}'


def generation(model=OPUS, cost=None, **usage):
    return {"providedModelName": model, "totalCost": cost, "usageDetails": {"total": sum(usage.values()), **usage}}


class FakeLangfuse(BaseHTTPRequestHandler):
    """Sign-in, the in-app agent's tRPC procedures and the observations of its trace."""

    state: dict

    def log_message(self, *args):
        pass

    def reply(self, body, status=200, cookie=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        if cookie:
            self.send_header("set-cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def trpc(self, body, status=200):
        self.reply({"result": {"data": {"json": body}}} if status == 200 else {"error": {"json": {"message": body}}}, status)

    def signed_in(self):
        return "next-auth.session-token=s1" in (self.headers.get("cookie") or "")

    def do_GET(self):
        state, url = self.state, urllib.parse.urlparse(self.path)
        if url.path == "/api/auth/csrf":
            return self.reply({"csrfToken": "csrf"})
        if url.path == "/api/auth/session":
            return self.reply({"user": {"email": "demo@langfuse.com"}} if self.signed_in() else {})
        if url.path == "/api/public/health":
            return self.reply({"version": "4.98.0"})
        if url.path == "/api/public/v2/observations":
            assert self.headers["authorization"].startswith("Basic ")
            assert urllib.parse.parse_qs(url.query)["traceId"] == ["arun_1-trace"]
            return self.reply({"data": state["generations"], "meta": {}})
        if url.path == "/api/trpc/inAppAgent.getConversation":
            assert self.signed_in()
            state["polls"] += 1
            call = {"id": "call_1", "function": {"name": "langfuse_queryMetrics", "arguments": '{"view": "observations"}'}}
            write = {"id": "call_2", "function": {"name": "langfuse_createScore", "arguments": "{}"}}
            messages = [{"role": "user", "content": state["message"]},
                        {"role": "assistant", "content": "", "toolCalls": [{"id": "call_0", "function": {"name": "getRequestContext", "arguments": "{}"}}, call]},
                        {"role": "tool", "toolCallId": "call_0", "content": "{}"},
                        {"role": "tool", "toolCallId": "call_1", "content": '{"rows": 3}'}]
            if state["polls"] == 1:
                return self.trpc({"messages": messages, "latestRun": {"id": "arun_1", "status": "RUNNING", "errorCode": None},
                                  "pendingToolApprovals": []})
            messages.append({"role": "assistant", "content": "", "toolCalls": [write]})
            if "call_2" not in state["decisions"]:
                return self.trpc({"messages": messages, "latestRun": {"id": "arun_1", "status": "AWAITING_APPROVAL", "errorCode": None},
                                  "pendingToolApprovals": [{"runId": "arun_1", "approvalRequest": {"toolCallId": "call_2", "toolName": "langfuse_createScore"}}]})
            messages += [{"role": "tool", "toolCallId": "call_2", "content": '{"isError": true, "content": "rejected"}'},
                         {"role": "assistant", "content": ANSWER}]
            return self.trpc({"messages": messages, "latestRun": {"id": "arun_2", "status": state["final"], "errorCode": None},
                              "pendingToolApprovals": []})
        self.reply({}, 404)

    def do_POST(self):
        state = self.state
        body = self.rfile.read(int(self.headers.get("content-length") or 0)).decode()
        if self.path == "/api/auth/callback/credentials":
            form = urllib.parse.parse_qs(body)
            ok = form["password"] == ["password"] and form["csrfToken"] == ["csrf"]
            return self.reply({"url": "/"}, cookie="next-auth.session-token=s1; Path=/" if ok else None)
        payload = json.loads(body)["json"]
        if self.path == "/api/trpc/inAppAgent.startRun":
            assert self.signed_in() and payload["projectId"] == "proj_1" and payload["conversationId"].startswith("aconv_")
            state["starts"] += 1
            if state["starts"] <= state["busy"]:
                return self.trpc("You already have 5 Halo runs in progress. Wait for one to finish.", 429)
            state["message"] = payload["message"]
            return self.trpc({"runId": "arun_1"})
        if self.path == "/api/trpc/inAppAgent.decideToolApproval":
            state["decisions"][payload["toolCallId"]] = payload["approved"]
            return self.trpc({})
        self.reply({}, 404)


@pytest.fixture()
def langfuse():
    state = {"polls": 0, "starts": 0, "busy": 0, "decisions": {}, "final": "SUCCEEDED",
             "generations": [generation(input=4, output=100, cache_read_input_tokens=1000, cache_creation_input_tokens=200)]}
    server = ThreadingHTTPServer(("127.0.0.1", 0), type("Handler", (FakeLangfuse,), {"state": state}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(state=state, host=f"http://127.0.0.1:{server.server_port}")
    server.shutdown()


def halo(langfuse, **kwargs):
    return halo_agent.run_halo("How many?", host=langfuse.host, email="demo@langfuse.com", password="password",
                               project_id="proj_1", traces_keys=("pk", "sk"), sleep=lambda s: None, **kwargs)


def test_a_run_is_driven_like_the_ui_and_approvals_are_rejected(langfuse):
    langfuse.state["busy"] = 1  # the first start hits the cap on active runs and is retried
    result = halo(langfuse)
    summary = result["summary"]
    assert result["answer"] == ANSWER and summary["status"] == "SUCCEEDED" and summary["langfuse_version"] == "4.98.0"
    assert langfuse.state["decisions"] == {"call_2": False} and summary["approvals_rejected"] == 1
    # Only Halo's langfuse_ tools are MCP calls; the rejected write counts as an error.
    assert summary["tool_calls"] == ["getRequestContext", "langfuse_queryMetrics", "langfuse_createScore"]
    assert (summary["mcp_tool_calls"], summary["mcp_tool_call_errors"]) == (2, 1)
    assert summary["trace_id"] == "arun_1-trace" and summary["model"] == OPUS
    assert (summary["input_tokens"], summary["cache_tokens"], summary["output_tokens"]) == (1204, 1000, 100)

    steps = result["trajectory"]["steps"]
    assert [s["source"] for s in steps] == ["user", "agent", "agent", "agent"]
    assert steps[1]["tool_calls"][1]["arguments"] == {"view": "observations"}
    assert [r["source_call_id"] for r in steps[1]["observation"]["results"]] == ["call_0", "call_1"]
    assert result["trajectory"]["final_metrics"]["total_prompt_tokens"] == 1204
    assert result["trajectory"]["agent"] == {"name": "halo", "version": "4.98.0", "model_name": OPUS}


def test_a_wrong_password_and_a_failed_run_are_reported(langfuse):
    with pytest.raises(halo_agent.HaloError, match="sign-in"):
        halo_agent.run_halo("x", host=langfuse.host, email="demo@langfuse.com", password="nope", project_id="proj_1")
    langfuse.state["final"] = "FAILED"
    assert halo(langfuse)["summary"]["status"] == "FAILED"


def test_cost_comes_from_the_trace_or_is_estimated_from_tokens():
    tokens = dict(input=1_000_000, output=1_000_000, cache_read_input_tokens=1_000_000, cache_creation_input_tokens=1_000_000)
    priced = halo_agent.summarize_usage([generation(cost=1.5, **tokens), generation(cost=0.5, **tokens)])
    assert (priced["cost_usd"], priced["cost_source"], priced["model_calls"]) == (2.0, "trace", 2)
    # Unpriced on the deployment: Langfuse's default prices, plus Bedrock's 10% for a regional profile.
    regional = halo_agent.summarize_usage([generation(**tokens)])
    assert regional["cost_source"] == "estimated" and regional["cost_usd"] == pytest.approx((4 + 20 + 5 + 0.2) * 1.1)
    assert halo_agent.estimated_cost("anthropic/claude-opus-5-5", {"input": 1e6, "output": 0, "cache_read": 0, "cache_write": 0}) == pytest.approx(4)
    assert halo_agent.estimated_cost("global.anthropic.claude-sonnet-5-5-v1:0", {"input": 0, "output": 1e6, "cache_read": 0, "cache_write": 0}) == pytest.approx(10)
    # The title call on a smaller model: priced on its own, and an unpriced one does not drop the rest.
    title = dict(input=1_000_000, output=0, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    mixed = halo_agent.summarize_usage([generation(cost=1.5, **tokens), generation(model="eu.anthropic.claude-haiku-5-5", **title)])
    assert mixed["cost_source"] == "estimated" and mixed["cost_usd"] == pytest.approx(1.5 + 0.1 * 1.1) and mixed["model"] == OPUS
    partial = halo_agent.summarize_usage([generation(cost=1.5, **tokens), generation(model="some-model", **title)])
    assert (partial["cost_usd"], partial["cost_source"]) == (1.5, "partial")
    unknown = halo_agent.summarize_usage([generation(model="some-model", **tokens)])
    assert unknown["cost_usd"] is None and unknown["cost_source"] == "none" and unknown["input_tokens"] == 3_000_000


def test_the_agent_writes_its_logs_for_harbor_and_the_verifier(langfuse, tmp_path, monkeypatch):
    for name, value in {"HALO_HOST": langfuse.host, "HALO_EMAIL": "demo@langfuse.com", "HALO_PASSWORD": "password",
                        "HALO_PROJECT_ID": "proj_1", "HALO_TRACES_PUBLIC_KEY": "pk", "HALO_TRACES_SECRET_KEY": "sk"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(halo_agent.time, "sleep", lambda s: None)
    uploads = {}

    class Sandbox:
        async def exec(self, command, **kwargs):
            uploads["mkdir"] = command

        async def upload_file(self, source, target):
            uploads[target] = open(source).read()

    agent = halo_agent.HaloAgent(logs_dir=tmp_path / "agent", model_name="anthropic/claude-opus-5-5")
    context = SimpleNamespace()
    asyncio.run(agent.setup(Sandbox()))
    asyncio.run(agent.run("How many?", Sandbox(), context))
    agent.populate_context_post_run(context)
    assert agent.version() == "4.98.0" and agent.mcp_servers == []
    assert (context.n_input_tokens, context.n_cache_tokens, context.n_output_tokens) == (1204, 1000, 100)
    assert context.cost_usd == pytest.approx((4 * 4.4 + 100 * 22 + 200 * 5.5 + 1000 * 0.22) / 1e6)
    assert json.loads(uploads["/logs/agent/halo.txt"]) == {"type": "result", "result": ANSWER}
    assert set(uploads) == {"mkdir", "/logs/agent/halo.txt", "/logs/agent/halo.json", "/logs/agent/trajectory.json"}

    monkeypatch.delenv("HALO_HOST")
    with pytest.raises(ValueError, match="HALO_HOST"):
        asyncio.run(agent.setup(Sandbox()))


def test_the_verifier_counts_halos_tool_calls_from_its_conversation(tmp_path):
    mcp_cost.build_suite(tmp_path, None, "bench")
    tests = tmp_path / "mcp-cost" / "no-connection-spend" / "tests"
    answer = dict(json.loads((tests / "expected.json").read_text())["expected_output"]["answer"], note="")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "halo.txt").write_text(json.dumps({"type": "result", "result": json.dumps(answer)}) + "\n")
    (logs / "halo.json").write_text(json.dumps({"mcp_tool_calls": 7, "mcp_tool_call_errors": 1, "mcp_tool_result_bytes": 900,
                                                "model": OPUS, "cost_source": "estimated"}))
    out = tmp_path / "out"
    env = {"CHECK_AGENT_LOGS": str(logs), "CHECK_OUT": str(out), "CHECK_TESTS": str(tests), "PATH": "/usr/bin:/bin"}
    subprocess.run([sys.executable, str(tests / "verify.py")], env=env, check=True, capture_output=True)
    reward = json.loads((out / "reward.json").read_text())
    assert (reward["correct"], reward["mcp_tool_calls"], reward["mcp_tool_call_errors"], reward["mcp_tool_result_bytes"]) == (1, 7, 1, 900)
    details = json.loads((out / "details.json").read_text())
    assert details["comment"] == "correct"
    assert details["categorical"]["halo_model"] == OPUS and details["categorical"]["halo_cost_source"] == "estimated"


def run(*args: str):
    return subprocess.run([sys.executable, str(SCRIPT), *args, "--dry-run"], capture_output=True, text=True, check=False)


def test_run_suite_runs_halo_on_mcp_cost_in_a_preview_only():
    done = run("mcp-cost", "--agent", "halo", "--langfuse-pr", "123", "-n", "8")
    assert done.returncode == 0, done.stderr
    job = done.stdout.split("job ")[1].split(":")[0]
    path = run_suite.ROOT / "build/configs" / f"{job}.json"
    cfg = json.loads(path.read_text())
    path.unlink()
    assert job.startswith("mcp-cost-halo-pr123-2")
    assert cfg["agents"] == [{"name": "halo", "import_path": "halo_agent:HaloAgent", "model_name": "anthropic/claude-opus-5-5"}]
    assert cfg["n_concurrent_trials"] == 4 and "concurrency 8 lowered to 4" in done.stdout
    for args in (["mcp-cost", "--agent", "halo"], ["discovery", "--agent", "halo"],
                 ["mcp-cost", "--agent", "halo", "--langfuse-pr", "123", "--ttl-ms", "0"]):
        refused = run(*args)
        assert refused.returncode == 2 and "halo" in refused.stderr, args


def test_halo_env_points_at_the_benchmark_project_of_the_preview():
    env = mcp_cost.halo_env({"base_url": "https://pr-1.preview.langfuse.com", "project_id": "p1", "public_key": "pk", "secret_key": "sk"})
    assert env["HALO_HOST"] == "https://pr-1.preview.langfuse.com" and env["HALO_PROJECT_ID"] == "p1"
    assert set(env) == {*halo_agent.ENV, "HALO_TRACES_PUBLIC_KEY", "HALO_TRACES_SECRET_KEY"}
