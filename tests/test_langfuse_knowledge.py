"""langfuse-knowledge: the catalog, its built tasks, the verifier, the Ask AI agent and its place in run_suite."""

import asyncio
import json
import re
import subprocess
import sys
import threading
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import ask_ai_agent
import build_tasks
import pytest
from conftest import ROOT, load_module
from test_verifiers import _results, _trial

SUITE = "langfuse-knowledge"
SCRIPT = ROOT / "scripts/run_suite.py"
EXPECTED = {"suite": SUITE, "slug": "lk-001", "prompt": "Can I create a read-only Langfuse API key?",
            "expected_output": {"reference_answer": "No.", "must_mention": ["no read-only keys", "keys are project-scoped"],
                                "must_not_say": ["Tick read-only when creating the key"]}}


@pytest.fixture
def verify():
    return load_module("knowledge_verify", ROOT / "verifiers" / SUITE / "verify.py")


def test_every_item_is_complete_and_names_langfuse():
    catalog = build_tasks.load_catalog(SUITE)
    assert len(catalog["items"]) == 51
    for item in catalog["items"]:
        out, meta = item["expected_output"], item["metadata"]
        assert "langfuse" in item["input"]["prompt"].lower(), meta["slug"]
        assert out["reference_answer"] and out["must_mention"] and out["must_not_say"], meta["slug"]
        assert all(url.startswith("https://langfuse.com/") for url in out["docs_urls"]), meta["slug"]
        assert meta["difficulty"] in ("easy", "medium", "hard") and meta["answer_status"] in ("verified", "needs-check")
    # Public repo: no support ticket numbers or email addresses.
    text = (ROOT / "datasets" / SUITE / "catalog.json").read_text().lower()
    assert "pylon" not in text and "@gmail" not in text


def test_tasks_are_built_with_the_question_the_reference_and_the_judge(tmp_path):
    assert build_tasks.build_suite(SUITE, tmp_path) == 51
    task = tmp_path / SUITE / "lk-134"
    config = tomllib.loads((task / "task.toml").read_text())
    expected = json.loads((task / "tests/expected.json").read_text())
    assert config["task"]["name"] == "agent-testing/langfuse-knowledge-lk-134"
    assert config["verifier"]["env"]["JUDGE_API_KEY"] == "${JUDGE_API_KEY:-}"
    assert (task / "instruction.md").read_text() == expected["prompt"] + "\n"
    assert "same data region" in expected["expected_output"]["reference_answer"]
    assert (task / "tests/judge_prompt.md").exists() and (task / "tests/common/judge.py").exists()
    # The reference answer stays out of the agent's container.
    assert "transfer_org" not in "".join(p.read_text(errors="ignore") for p in (task / "environment").rglob("*") if p.is_file())


def test_the_verdict_becomes_the_metrics(verify, tmp_path, monkeypatch):
    out = _trial(tmp_path, monkeypatch, answer="No, keys are project-scoped.", expected=EXPECTED)
    seen = {}

    def judge(system, user, *, task, metadata=None, tries=2):
        seen.update(system=system, user=user)
        return {"verdict": "partially_correct", "contradicts_reference": False, "abstained": False, "rationale": "Half.",
                "must_mention": [{"fact": "a", "covered": True}, {"fact": "b", "covered": False}],
                "must_not_say": [{"statement": "c", "violated": False}]}

    monkeypatch.setattr(verify.judge, "ask_json", judge)
    verify.main()
    reward, details = _results(out)
    assert reward == {"answer_found": 1, "correct": 0, "answer_score": 0.5, "must_mention_coverage": 0.5,
                      "must_not_say_violations": 0, "contradiction": 0, "abstained": 0, "judge_ok": 1}
    assert details["categorical"] == {"verdict": "partially_correct"} and details["comment"] == "partially_correct: Half."
    assert "<reference_answer>\nNo.\n</reference_answer>" in seen["user"] and "- keys are project-scoped" in seen["user"]

    monkeypatch.setattr(verify.judge, "ask_json", lambda *a, **k: {
        "verdict": "incorrect", "must_mention": [], "must_not_say": [{"statement": "c", "violated": True}]})
    verify.main()
    reward, _ = _results(out)
    assert reward["correct"] == 0 and reward["contradiction"] == 1 and reward["must_mention_coverage"] == 0


def test_no_answer_and_a_failed_judge_are_reported(verify, tmp_path, monkeypatch):
    out = _trial(tmp_path, monkeypatch, answer="", expected=EXPECTED)
    monkeypatch.setattr(verify.judge, "ask_json", lambda *a, **k: pytest.fail("the judge is not asked without an answer"))
    verify.main()
    reward, details = _results(out)
    assert reward["answer_found"] == 0 and reward["correct"] == 0 and reward["abstained"] == 1
    assert details["categorical"] == {"verdict": "no_answer"}

    (tmp_path / "b").mkdir()
    out = _trial(tmp_path / "b", monkeypatch, answer="Yes.", expected=EXPECTED)
    monkeypatch.setattr(verify.judge, "ask_json", lambda *a, **k: {"verdict": "maybe"})
    verify.main()
    reward, details = _results(out)
    assert reward == {"answer_found": 1, "judge_ok": 0} and "maybe" in details["judge_error"]


class FakeInkeep(BaseHTTPRequestHandler):
    state: dict

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.state["requests"].append({"path": self.path, "auth": self.headers["authorization"], "body": body})
        status, reply = self.state["replies"].pop(0)
        data = reply.encode() if isinstance(reply, str) else json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def inkeep():
    state = {"requests": [], "replies": []}
    server = ThreadingHTTPServer(("127.0.0.1", 0), type("Handler", (FakeInkeep,), {"state": state}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}/v1", state=state)
    server.shutdown()


def completion(text):
    return {"id": "chat_1", "model": "inkeep-qa-expert", "usage": {"prompt_tokens": 12, "completion_tokens": 30},
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": text}}]}


def test_ask_ai_is_asked_once_and_retries_a_busy_server(inkeep):
    inkeep.state["replies"] = [(503, {}), (200, completion("No. [(1)](https://langfuse.com/faq/all/api-limits)"))]
    result = ask_ai_agent.ask("Can I?", base_url=inkeep.url, key="sk-test", sleep=lambda s: None)
    request = inkeep.state["requests"][-1]
    assert request["path"] == "/v1/chat/completions" and request["auth"] == "Bearer sk-test"
    assert request["body"] == {"model": "inkeep-qa-expert", "messages": [{"role": "user", "content": "Can I?"}], "stream": False}
    assert result["answer"].startswith("No.") and result["summary"]["links"] == ["https://langfuse.com/faq/all/api-limits"]
    assert result["summary"]["input_tokens"] == 12 and result["summary"]["status"] == "SUCCEEDED"
    assert [s["source"] for s in result["trajectory"]["steps"]] == ["user", "agent"]
    assert result["trajectory"]["agent"]["name"] == "ask-ai"

    inkeep.state["replies"] = [(401, {"error": "no"})]
    with pytest.raises(ask_ai_agent.AskAiError, match="401"):
        ask_ai_agent.ask("Can I?", base_url=inkeep.url, sleep=lambda s: None)


def test_the_ask_ai_agent_writes_its_logs_for_harbor_and_the_verifier(inkeep, tmp_path, monkeypatch):
    inkeep.state["replies"] = [(200, completion("Yes."))]
    monkeypatch.setenv("INKEEP_BASE_URL", inkeep.url)
    monkeypatch.delenv("INKEEP_API_KEY", raising=False)
    uploads = {}

    class Environment:
        async def exec(self, command):
            uploads["mkdir"] = command

        async def upload_file(self, source, target):
            uploads[str(target)] = source.read_text()

    agent = ask_ai_agent.AskAiAgent(logs_dir=tmp_path / "agent", model_name="inkeep/inkeep-qa-expert")
    context = SimpleNamespace(n_input_tokens=None, n_output_tokens=None)
    asyncio.run(agent.run("Can I?", Environment(), context))
    agent.populate_context_post_run(context)
    assert inkeep.state["requests"][0]["auth"] == "Bearer placeholder"  # a proxy adds the real key
    assert inkeep.state["requests"][0]["body"]["model"] == "inkeep-qa-expert"
    assert json.loads(uploads["/logs/agent/ask-ai.txt"]) == {"type": "result", "result": "Yes."}
    assert set(uploads) == {"mkdir", "/logs/agent/ask-ai.txt", "/logs/agent/ask-ai.json", "/logs/agent/trajectory.json"}
    assert (context.n_input_tokens, context.n_output_tokens) == (12, 30)


def ui_stream(*deltas, error=None):
    events = [{"type": "start"}, *({"type": "text-delta", "id": "t", "delta": d} for d in deltas)]
    if error:
        events.append({"type": "error", "errorText": error})
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"


def test_ask_ai_through_the_docs_site_reads_the_stream_and_retries_a_failed_answer(inkeep):
    site = inkeep.url.removesuffix("/v1")
    inkeep.state["replies"] += [(200, ui_stream(error="upstream failed")), (200, ui_stream("Yes, see ", "https://langfuse.com/docs/x."))]
    result = ask_ai_agent.ask_site("Can I?", site=site + "/", sleep=lambda s: None)
    assert result["answer"] == "Yes, see https://langfuse.com/docs/x."
    assert result["summary"]["model"] == "docs-site" and result["summary"]["host"] == site
    assert result["summary"]["links"] == ["https://langfuse.com/docs/x."]
    requests = inkeep.state["requests"]
    assert [r["path"] for r in requests] == ["/api/chat", "/api/chat"]
    (message,) = requests[0]["body"]["messages"]
    assert message["role"] == "user" and message["parts"] == [{"type": "text", "text": "Can I?"}]  # no page context

    inkeep.state["replies"] += [(200, ui_stream("Yes, se", error="upstream failed"))] * 2  # a cut-off answer is no answer
    with pytest.raises(ask_ai_agent.AskAiError, match="upstream failed"):
        ask_ai_agent.ask_site("Can I?", site=site, attempts=2, sleep=lambda s: None)
    inkeep.state["replies"].append((401, {"error": "sign in"}))
    with pytest.raises(ask_ai_agent.AskAiError, match="401"):
        ask_ai_agent.ask_site("Can I?", site=site, sleep=lambda s: None)


def test_run_suite_asks_ask_ai_through_the_docs_site():
    done = run(SUITE, "--agent", "ask-ai", "--ask-ai-site", "--tasks", "lk-001")
    assert done.returncode == 0, done.stderr
    assert "job langfuse-knowledge-ask-ai-site-2" in done.stdout
    name = re.search(r"job (\S+):", done.stdout).group(1)
    path = ROOT / f"build/configs/{name}.json"
    cfg = json.loads(path.read_text())
    path.unlink()
    assert cfg["agents"][0]["model_name"] == "langfuse-docs/docs-site"
    assert run(SUITE, "--agent", "halo", "--langfuse-pr", "1", "--ask-ai-site").returncode == 2


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args, "--dry-run"], capture_output=True, text=True, check=False)


def test_run_suite_runs_ask_ai_and_halo_on_the_knowledge_dataset():
    done = run(SUITE, "--agent", "ask-ai", "--tasks", "lk-001", "--job-name", "test-knowledge")
    assert done.returncode == 0, done.stderr
    path = ROOT / "build/configs/test-knowledge.json"
    cfg = json.loads(path.read_text())
    path.unlink()
    assert cfg["agents"] == [{"name": "ask-ai", "import_path": "ask_ai_agent:AskAiAgent", "model_name": "inkeep/inkeep-qa-expert"}]
    assert cfg["datasets"][0]["path"].endswith("build/runs/test-knowledge/langfuse-knowledge")

    done = run(SUITE, "--agent", "halo", "--langfuse-pr", "123", "-n", "8")
    assert done.returncode == 0 and "lowered to 4" in done.stdout and "pr-123.preview.langfuse.com" in done.stdout
    assert "job langfuse-knowledge-halo-pr123-2" in done.stdout
    for args in ([SUITE, "--agent", "halo"], ["discovery", "--agent", "ask-ai"], [SUITE, "--agent", "ask-ai", "--langfuse-pr", "1"],
                 [SUITE, "--access", "mcp"]):
        assert run(*args).returncode == 2, args
