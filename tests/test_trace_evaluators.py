import ast
import datetime as dt
import json
import tomllib

import build_tasks
import checks
import pytest
import seed as proxy_seed
import server
import trace_evaluators_v1 as teval
from conftest import ROOT, load_module

NOW = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.UTC)
WORKSPACES = ROOT / "fixtures/workspaces/skills/trace-evaluator-testing"
EXPECTED_WORKSPACES = (
    "01-order-assistant",
    "02-treasury-assistant",
    "03-it-helpdesk",
    "04-travel-concierge",
    "05-legal-research",
    "06-claims-adjudicator",
    "07-clinical-intake",
    "08-repo-migrator",
    "09-onboarding-wizard",
    "10-vendor-negotiator",
)


def _span_attrs(span: dict) -> dict[str, str | list[str]]:
    out: dict[str, str | list[str]] = {}
    for item in span["attributes"]:
        val = item["value"]
        if "stringValue" in val:
            out[item["key"]] = val["stringValue"]
        elif "arrayValue" in val:
            out[item["key"]] = [v["stringValue"] for v in val["arrayValue"]["values"]]
    return out


@pytest.mark.parametrize("fixture_name", teval.FIXTURES)
def test_every_trace_evaluator_fixture_is_deterministic_and_batched(fixture_name):
    a = teval.build(fixture_name, NOW)
    b = teval.build(fixture_name, NOW)
    assert [(t.name, t.environment, t.user_id, t.start, len(t.observations)) for t in a.traces] == [
        (t.name, t.environment, t.user_id, t.start, len(t.observations)) for t in b.traces
    ]
    batches = teval.otlp_batches(a.traces)
    total_spans = sum(
        len(scope["spans"])
        for batch in batches
        for res in batch["resourceSpans"]
        for scope in res["scopeSpans"]
    )
    assert total_spans == a.observation_count
    assert all(len(json.dumps(batch)) < 1_200_000 for batch in batches)


def test_scenario_specific_trace_structures():
    # 01: 4 contradictions, root output omits raw tool results
    f01 = teval.build("teval-01-tool-contradiction-judge", NOW)
    assert len(f01.truth["contradiction_trace_ids"]) == 4
    assert all(set(t.observations[0].output.keys()) == {"reply"} for t in f01.traces)

    # 02: 7 compliant + 5 violations, code-eval fixture needs no LLM connection
    f02 = teval.build("teval-02-2fa-sequence-code-eval", NOW)
    assert len(f02.truth["compliant_trace_ids"]) == 7
    assert len(f02.truth["violation_trace_ids"]) == 5
    assert f02.ensure_llm_connection is False

    # 03: 4 escalation categories with 3 traces each
    f03 = teval.build("teval-03-pydantic-ai-escalation", NOW)
    assert {k: len(v) for k, v in f03.truth["outcomes"].items()} == {
        "resolved_self_service": 3,
        "escalated_after_diagnostics": 3,
        "escalated_prematurely": 3,
        "unresolved_without_escalation": 3,
    }

    # 04: nested visa_rules_llm generation sits under visa_specialist_subagent span
    f04 = teval.build("teval-04-multithreaded-subagent", NOW)
    spans04 = {s["name"]: s for s in teval.otlp_spans(f04.traces[0])}
    assert spans04["visa_rules_llm"]["parentSpanId"] == spans04["visa_specialist_subagent"]["spanId"]
    assert len(f04.truth["omitted_visa_rule_trace_ids"]) == 4

    # 05: customer_tier metadata only on root agent span, gpt-5 only on child synthesizer
    f05 = teval.build("teval-05-unpropagated-filter-trap", NOW)
    spans05 = teval.otlp_spans(f05.traces[0])
    root_attrs = _span_attrs(spans05[0])
    synth_attrs = _span_attrs(spans05[-1])
    assert root_attrs.get("langfuse.observation.metadata.customer_tier") == "enterprise"
    assert "langfuse.observation.model.name" not in root_attrs
    assert synth_attrs.get("langfuse.observation.model.name") == "gpt-5"
    assert "langfuse.observation.metadata.customer_tier" not in synth_attrs

    # 06: zero generation observations
    f06 = teval.build("teval-06-no-generations-spans", NOW)
    assert all(o.type != "generation" for t in f06.traces for o in t.observations)

    # 07: generations exist but carry neither input nor output
    f07 = teval.build("teval-07-empty-generation-io", NOW)
    gen_spans = [
        _span_attrs(s)
        for t in f07.traces
        for s in teval.otlp_spans(t)
        if _span_attrs(s)["langfuse.observation.type"] == "generation"
    ]
    assert gen_spans
    assert all("langfuse.observation.input" not in a and "langfuse.observation.output" not in a for a in gen_spans)

    # 08: one trace >1M message chars and one trace >1,000 generation+tool observations
    f08 = teval.build("teval-08-oversized-trace-limit", NOW)
    by_id = {t.trace_id: t for t in f08.traces}
    char_trace = by_id[f08.truth["oversized_char_trace_id"]]
    char_total = sum(
        len(json.dumps(o.input)) + len(json.dumps(o.output))
        for o in char_trace.observations
        if o.type == "generation"
    )
    assert char_total > 1_000_000
    obs_trace = by_id[f08.truth["oversized_obs_trace_id"]]
    gen_and_tool = sum(1 for o in obs_trace.observations if o.type in {"generation", "tool"})
    assert gen_and_tool > 1_000

    # 09: scope and resource attributes report Python SDK 3.2.0
    f09 = teval.build("teval-09-legacy-sdk-v3-ingestion", NOW)
    batch09 = teval.otlp_batches(f09.traces)[0]["resourceSpans"][0]
    assert batch09["scopeSpans"][0]["scope"] == {"name": "langfuse-sdk", "version": "3.2.0"}
    res09 = {a["key"]: a["value"]["stringValue"] for a in batch09["resource"]["attributes"]}
    assert res09["langfuse.sdk.version"] == "3.2.0"

    # 10: generations use custom envelope_v2 / decision_frame dicts without role/content
    f10 = teval.build("teval-10-custom-payload-format", NOW)
    gens10 = [o for t in f10.traces for o in t.observations if o.type == "generation"]
    assert gens10
    for g in gens10:
        assert set(g.input.keys()) == {"envelope_v2"}
        assert set(g.output.keys()) == {"decision_frame"}


def test_starter_workspaces_exist_and_parse_cleanly():
    found = sorted(p.name for p in WORKSPACES.iterdir() if p.is_dir())
    assert tuple(found) == EXPECTED_WORKSPACES
    for py_file in WORKSPACES.rglob("*.py"):
        ast.parse(py_file.read_text(), filename=str(py_file))
    for json_file in (*WORKSPACES.rglob("package.json"), *WORKSPACES.rglob("tsconfig.json")):
        json.loads(json_file.read_text())
    assert "langfuse==3.2.0" in (WORKSPACES / "09-onboarding-wizard/requirements.txt").read_text()


def test_build_task_seeds_project_fixture_and_supports_langfuse_dataset(tmp_path, monkeypatch):
    sample_rows = [
        {
            "id": "item-teval-01",
            "status": "ACTIVE",
            "input": {"prompt": "Evaluate whether order-assistant claims refunds succeeded when the tool failed."},
            "expectedOutput": {},
            "metadata": {
                "slug": "teval-01-tool-contradiction-judge",
                "fixture": "skills/trace-evaluator-testing/01-order-assistant",
                "project_fixture": "teval-01-tool-contradiction-judge",
            },
        }
    ]
    monkeypatch.setattr(
        "skill_sources._get",
        lambda base, auth, path, **params: {"data": sample_rows, "meta": {"totalPages": 1}},
    )
    set_slug, count = build_tasks.build_langfuse_dataset(
        "skills", "skill-testing/trace-evaluators", tmp_path, skip_judge=True
    )
    assert set_slug == "skill-testing-trace-evaluators" and count == 1
    task = tmp_path / "skills" / set_slug / "teval-01-tool-contradiction-judge"
    compose = (task / "environment/docker-compose.yaml").read_text()
    assert "SEED_FIXTURE: teval-01-tool-contradiction-judge" in compose
    assert (task / "environment/langfuse-proxy/trace_evaluators_v1.py").exists()
    assert (task / "environment/app/main.py").exists()
    cfg = tomllib.loads((task / "task.toml").read_text())
    assert cfg["metadata"]["project_fixture"] == "teval-01-tool-contradiction-judge"
    exp = json.loads((task / "tests/expected.json").read_text())
    assert exp["skip_judge"] is True

    with pytest.raises(ValueError, match="invalid project_fixture"):
        build_tasks.compose("skills", "bad-slug", seed_fixture="nonexistent-fixture")


def test_skills_verifier_skips_judge_and_attaches_harness_snapshot(tmp_path, monkeypatch):
    from common import trial

    skills = load_module("skills_verify_no_judge", ROOT / "verifiers/skills/verify.py")
    logs, ws, out, tests = (tmp_path / d for d in ("agent", "app", "verifier", "tests"))
    for d in (logs, ws, out, tests):
        d.mkdir()
    (logs / "claude-code.txt").write_text(json.dumps({"type": "result", "result": "Configured trace rule."}))
    (tests / "fixture_manifest.json").write_text("{}")
    (tests / "expected.json").write_text(
        json.dumps({"suite": "skills", "slug": "teval-01", "prompt": "Evaluate.", "skip_judge": True})
    )
    usage_file = tmp_path / "usage.json"
    usage_payload = {
        "ok": True,
        "evaluators": [{"id": "ev-1", "name": "contradiction-judge", "type": "llm_as_judge"}],
        "evaluation_rules": [{"id": "rule-1", "target": "trace", "enabled": True}],
        "calls": {"calls": 5, "errors": 0, "reached": True, "surface": "http"},
    }
    usage_file.write_text(json.dumps(usage_payload))
    monkeypatch.setattr(trial, "AGENT_LOGS", logs)
    monkeypatch.setattr(trial, "WORKSPACE", ws)
    monkeypatch.setattr(trial, "OUT", out)
    monkeypatch.setattr(trial, "TESTS", tests)
    monkeypatch.setattr(skills, "USAGE", usage_file)

    def judge_must_not_run(*a, **k):
        raise AssertionError("judge should not be called when skip_judge is set")

    monkeypatch.setattr(skills.judge, "ask", judge_must_not_run)
    skills.main()
    reward = json.loads((out / "reward.json").read_text())
    details = json.loads((out / "details.json").read_text())
    assert reward == {"answer_found": 1, "skill_used": 0}
    assert details["judge_skipped"] is True
    assert details["harness"]["evaluation_rules"][0]["target"] == "trace"


def test_collect_records_evaluators_and_evaluation_rules(tmp_path, monkeypatch):
    state_file = tmp_path / "state.json"
    out_dir = tmp_path / "out"
    task_file = tmp_path / "task.json"
    state_file.write_text(json.dumps({
        "ready": True,
        "truth": {},
        "before": {"prompts": {}, "datasets": [], "dashboards": [], "scores": {}},
        "project": {"id": "p1", "name": "langfuse_usage-test", "base_url": "http://localhost:9",
                    "public_key": "pk", "secret_key": "sk"},
    }))
    task_file.write_text(json.dumps({"slug": "teval-01", "expected_output": {}}))
    monkeypatch.setattr(server, "STATE", state_file)
    monkeypatch.setattr(server, "OUT", out_dir)
    monkeypatch.setattr(server, "CALLS", out_dir / "calls.jsonl")
    monkeypatch.setattr(server, "TASK", task_file)
    monkeypatch.setattr(server, "delete_project", lambda: None)
    monkeypatch.setattr(checks, "snapshot", lambda c: {"prompts": {}, "datasets": [], "dashboards": [], "scores": {}})
    monkeypatch.setattr(
        checks,
        "evaluators_snapshot",
        lambda c: {
            "evaluators": [{"id": "ev-1", "type": "code"}],
            "evaluation_rules": [{"id": "rl-1", "target": "trace", "enabled": False}],
        },
    )
    assert server.collect() == 0
    written = json.loads((out_dir / "usage.json").read_text())
    assert written["ok"] is True
    assert written["evaluators"] == [{"id": "ev-1", "type": "code"}]
    assert written["evaluation_rules"] == [{"id": "rl-1", "target": "trace", "enabled": False}]

    with pytest.raises(ValueError, match="unknown seed fixture"):
        proxy_seed.seed(None, "unknown-fixture", now=NOW)


def test_generation_chat_inputs_are_json_strings_and_tags_are_otel_arrays():
    f01 = teval.build("teval-01-tool-contradiction-judge", NOW)
    f01.traces[0].tags = ["orders", "prod"]
    spans = teval.otlp_spans(f01.traces[0])
    root_raw = {a["key"]: a["value"] for a in spans[0]["attributes"]}
    assert root_raw["langfuse.trace.tags"] == {
        "arrayValue": {"values": [{"stringValue": "orders"}, {"stringValue": "prod"}]}
    }
    gen_raw = {a["key"]: a["value"] for a in spans[1]["attributes"]}
    assert "stringValue" in gen_raw["langfuse.observation.input"]
    parsed_messages = json.loads(gen_raw["langfuse.observation.input"]["stringValue"])
    assert isinstance(parsed_messages, list) and parsed_messages[0]["role"] == "system"


def test_gateway_urls_follow_custom_host_even_when_provider_vars_are_stripped(monkeypatch):
    monkeypatch.delenv("LANGFUSE_GATEWAY_HOST", raising=False)
    monkeypatch.setenv("MODEL_PROXY_OPENAI_URL", "https://us.gateway.cloud.langfuse.com/openai")
    monkeypatch.setenv("MODEL_PROXY_ANTHROPIC_URL", "https://us.gateway.cloud.langfuse.com/anthropic")
    assert proxy_seed._gateway_urls() == (
        "https://us.gateway.cloud.langfuse.com/openai/v1",
        "https://us.gateway.cloud.langfuse.com/anthropic",
    )

    monkeypatch.setenv("LANGFUSE_GATEWAY_HOST", "https://custom.gateway.internal/")
    assert proxy_seed._gateway_urls() == (
        "https://custom.gateway.internal/openai/v1",
        "https://custom.gateway.internal/anthropic",
    )
