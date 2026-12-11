import asyncio
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from agent_testing_langfuse import (DEFAULT_RESULTS_PROJECT_ID, PLACEHOLDER_KEYS, AgentTestingLangfusePlugin,
                                    results_project_id)

TRAJECTORY = {
    "schema_version": "ATIF-v1.6",
    "session_id": "claude-session-uuid",
    "agent": {"name": "claude-code", "version": "2.1.0", "model_name": "claude-sonnet-5-5"},
    "steps": [
        {"step_id": 1, "timestamp": "2026-11-27T10:00:00Z", "source": "user", "message": "Fix the bot"},
        {"step_id": 2, "timestamp": "2026-11-27T10:00:05Z", "source": "agent", "message": "Reading it.",
         "tool_calls": [{"tool_call_id": "t1", "function_name": "Bash", "arguments": {"command": "ls"}}],
         "observation": {"results": [{"source_call_id": "t1", "content": "bot/"}]},
         "metrics": {"prompt_tokens": 100, "completion_tokens": 10}},
    ],
}
METADATA = "harbor_job:skills-x,harbor_suite:skills,harbor_set:prompt-migration,harbor_agent:claude-code"


@pytest.fixture()
def env(monkeypatch):
    for var in ("RESULTS_LANGFUSE_PUBLIC_KEY", "RESULTS_LANGFUSE_SECRET_KEY", "RESULTS_LANGFUSE_BASE_URL",
                "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL", "HARBOR_TRACE_ENVIRONMENT",
                "RESULTS_LANGFUSE_PROJECT_ID", "LANGFUSE_PROJECT_ID"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HARBOR_TRACE_METADATA", METADATA)
    return monkeypatch


def trial(tmp_path, name="debug-order-replies__AbC123"):
    d = tmp_path / name
    (d / "agent").mkdir(parents=True)
    (d / "verifier").mkdir()
    (d / "agent/trajectory.json").write_text(json.dumps(TRAJECTORY))
    (d / "verifier/details.json").write_text(json.dumps(
        {"categorical": {"root_cause": "prompt", "unset": None}, "comment": "Found the prompt bug."}))
    (d / "result.json").write_text(json.dumps({
        "trial_name": name, "task_name": "debug-order-replies", "source": None,
        "config": {"job_id": "job-1", "agent": {"name": "claude-code", "model_name": "anthropic/claude-sonnet-5-5"}},
        "verifier_result": {"rewards": {"task_completed": 1, "claims": 0.5}},
        "agent_execution": {"started_at": "2026-11-27T10:00:00Z", "finished_at": "2026-11-27T10:00:10Z"}}))
    return d


def test_configuration_comes_from_the_job_environment(env):
    env.setenv("RESULTS_LANGFUSE_PUBLIC_KEY", "pk-results")
    env.setenv("RESULTS_LANGFUSE_SECRET_KEY", "sk-results")
    env.setenv("LANGFUSE_PUBLIC_KEY", "pk-default")
    env.setenv("LANGFUSE_SECRET_KEY", "sk-default")
    plugin = AgentTestingLangfusePlugin()
    assert plugin._client.base_url == "https://cloud.langfuse.com"
    assert plugin._environment == "agent-testing"
    assert plugin._dataset == "agent-testing/skills"  # one Langfuse dataset per harbor_suite value: runs compare across jobs
    assert plugin._tags == ["skills", "prompt-migration", "claude-code"]
    assert plugin._metadata["harbor_job"] == "skills-x"


def test_without_keys_results_go_to_the_default_project(env):
    plugin = AgentTestingLangfusePlugin()  # a proxy adds the organization key
    assert plugin._enabled
    assert plugin._client.project_id == DEFAULT_RESULTS_PROJECT_ID == "cmq89cdm501bvad0d3ffeadia"
    assert plugin._client._auth == "Basic " + base64.b64encode(":".join(PLACEHOLDER_KEYS).encode()).decode()


def test_a_project_key_sends_no_project_id(env):
    env.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    env.setenv("LANGFUSE_SECRET_KEY", "sk")
    assert results_project_id() is None
    env.setenv("RESULTS_LANGFUSE_PROJECT_ID", "proj-org")  # an organization key set here names its project
    assert results_project_id() == "proj-org"


@pytest.mark.parametrize("keys", [False, True])
def test_project_id_none_sends_nothing(env, capsys, keys):
    env.setenv("RESULTS_LANGFUSE_PROJECT_ID", "none")
    if keys:  # even with keys on the host
        env.setenv("RESULTS_LANGFUSE_PUBLIC_KEY", "pk")
        env.setenv("RESULTS_LANGFUSE_SECRET_KEY", "sk")
    plugin = AgentTestingLangfusePlugin()
    assert not plugin._enabled
    asyncio.run(plugin.on_job_start(object()))
    asyncio.run(plugin.on_job_end(None))
    assert "nothing is sent" in capsys.readouterr().err


def test_details_json_gives_the_comment_and_the_categorical_scores(env, tmp_path):
    env.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    env.setenv("LANGFUSE_SECRET_KEY", "sk")
    plugin = AgentTestingLangfusePlugin()
    d = trial(tmp_path)
    assert plugin.score_comment(d) == "Found the prompt bug."
    assert plugin.extra_scores(d) == [{"name": "root_cause", "value": "prompt", "dataType": "CATEGORICAL",
                                       "comment": "Found the prompt bug."}]


@pytest.fixture()
def server():
    calls = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _reply(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            calls.append(("GET", self.path, dict(self.headers), None))
            self._reply(404 if "/datasets/" in self.path or "/dataset-items/" in self.path else 200, {"data": []})

        def do_POST(self):
            body = self.rfile.read(int(self.headers["content-length"]))
            calls.append(("POST", self.path, dict(self.headers), body))
            self._reply(200, {"id": "ds-1"} if self.path == "/api/public/v2/datasets" else {})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", calls
    srv.shutdown()


def test_a_trial_is_sent_with_v4_ingestion_and_the_job_settings(env, tmp_path, server):
    url, calls = server
    env.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    env.setenv("LANGFUSE_SECRET_KEY", "sk")
    env.setenv("LANGFUSE_BASE_URL", url)
    plugin = AgentTestingLangfusePlugin()
    plugin._job_dir, plugin._job_name, plugin._job_id = tmp_path, "skills-x", "job-1"
    d = trial(tmp_path)

    class Event:
        class config:
            trial_name = d.name

    asyncio.run(plugin._on_trial_ended(Event()))
    assert plugin._failures == 0
    otlp = next(c for c in calls if c[1] == "/api/public/otel/v1/traces")
    headers = {k.lower(): v for k, v in otlp[2].items()}
    assert headers["x-langfuse-ingestion-version"] == "4"  # v4 ingestion, not the older batch path
    scores = {json.loads(c[3])["name"]: json.loads(c[3]) for c in calls if c[1] == "/api/public/scores"}
    assert set(scores) == {"task_completed", "claims", "root_cause"}
    assert {s["environment"] for s in scores.values()} == {"agent-testing"}
    assert scores["task_completed"]["comment"] == "Found the prompt bug."
    assert scores["task_completed"]["metadata"]["harbor_suite"] == "skills"
    assert len({s["traceId"] for s in scores.values()}) == 1


def test_an_organization_key_names_the_results_project_on_every_request(env, tmp_path, server):
    url, calls = server
    env.setenv("RESULTS_LANGFUSE_PROJECT_ID", "proj-results")  # no keys: a proxy adds the organization key
    env.setenv("RESULTS_LANGFUSE_BASE_URL", url)
    plugin = AgentTestingLangfusePlugin()
    assert plugin._enabled
    plugin._job_dir, plugin._job_name, plugin._job_id = tmp_path, "skills-x", "job-1"
    d = trial(tmp_path)

    class Event:
        class config:
            trial_name = d.name

    asyncio.run(plugin._on_trial_ended(Event()))
    assert plugin._failures == 0
    assert calls
    for _, path, headers, _ in calls:
        assert {k.lower(): v for k, v in headers.items()}["langfuse-project-id"] == "proj-results", path
