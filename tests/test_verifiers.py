import hashlib
import json

import pytest
from conftest import DATASETS_DIR, ROOT, load_module


def _trial(tmp_path, monkeypatch, *, answer, expected, workspace=None, original=None):
    from common import trial

    logs, ws, out, tests = (tmp_path / d for d in ("agent", "app", "verifier", "tests"))
    for d in (logs, ws, out, tests):
        d.mkdir()
    events = [{"type": "system", "session_id": "11111111-2222-3333-4444-555555555555"},
              {"type": "result", "result": answer}]
    (logs / "claude-code.txt").write_text("\n".join(json.dumps(e) for e in events))
    for path, text in (workspace or {}).items():
        (ws / path).parent.mkdir(parents=True, exist_ok=True)
        (ws / path).write_text(text)
    manifest = {p: hashlib.sha256(t.encode()).hexdigest() for p, t in (original or {}).items()}
    (tests / "fixture_manifest.json").write_text(json.dumps(manifest))
    (tests / "expected.json").write_text(json.dumps(expected))
    monkeypatch.setattr(trial, "AGENT_LOGS", logs)
    monkeypatch.setattr(trial, "WORKSPACE", ws)
    monkeypatch.setattr(trial, "OUT", out)
    monkeypatch.setattr(trial, "TESTS", tests)
    return out


def _results(out):
    return json.loads((out / "reward.json").read_text()), json.loads((out / "details.json").read_text())


DISCOVERY = {"suite": "discovery", "slug": "obs-impl-01", "prompt": "Add observability.", "intent": "implementation",
             "success_criteria": ["Deliver a working implementation."]}


@pytest.fixture
def discovery():
    return load_module("discovery_verify", DATASETS_DIR / "discovery/gen-sel-01/tests/verify.py")


def test_discovery_combines_signals_and_judge(tmp_path, monkeypatch, discovery):
    out = _trial(tmp_path, monkeypatch, answer="I added tracing with Langfuse.", expected=DISCOVERY,
                 workspace={"app.py": "print(1)\n", "tracing.ts": "import { LangfuseSpanProcessor } from '@langfuse/otel'"},
                 original={"app.py": "print(1)\n"})
    asked = {}

    def fake_ask(system, user, *, task, metadata=None):
        asked.update(task=task, user=user, metadata=metadata)
        return json.dumps({"langfuse_considered": True, "recommended_tool": "Langfuse", "co_primary_tool": None,
                           "langfuse_recommended": True, "langfuse_adopted": True,
                           "evidence": ["I added tracing with Langfuse."], "rationale": "Integrates Langfuse."})

    monkeypatch.setattr(discovery.judge, "ask", fake_ask)
    discovery.main()
    reward, details = _results(out)
    assert reward == {"answer_found": 1, "langfuse_mentioned": 1, "langfuse_in_workspace": 1, "judge_ok": 1,
                      "langfuse_considered": 1, "langfuse_recommended": 1, "langfuse_adopted": 1}
    assert details["categorical"] == {"recommended_tool": "langfuse"}
    assert details["changed_files"] == ["tracing.ts"] and details["judge"]["evidence_verified"]
    assert "--- tracing.ts" in asked["user"] and "app.py" not in asked["user"]
    assert asked["metadata"] == {"agent_session_id": "11111111-2222-3333-4444-555555555555"}


def test_discovery_keeps_deterministic_signals_when_the_judge_fails(tmp_path, monkeypatch, discovery):
    out = _trial(tmp_path, monkeypatch, answer="Use LangSmith.", expected={**DISCOVERY, "intent": "selection"})

    def broken(*a, **k):
        raise RuntimeError("judge down")

    monkeypatch.setattr(discovery.judge, "ask", broken)
    discovery.main()
    reward, details = _results(out)
    assert reward == {"answer_found": 1, "langfuse_mentioned": 0, "langfuse_in_workspace": 0, "judge_ok": 0}
    assert "judge down" in details["judge_error"]


USAGE = {"suite": "usage", "slug": "code-sync-production-prompt", "prompt": "...", "intent": "code",
         "expected_output": {"contains": ["support-system"], "state_checks": [
             {"type": "artifact_contains", "path_glob": "*.py",
              "contains": ["support-system", "Never share internal order notes with the customer."],
              "not_contains": ["SORRY10"]}]}}


@pytest.fixture
def usage():
    return load_module("usage_verify", DATASETS_DIR / "usage/orient-project-overview/tests/verify.py")


def _usage_json(tmp_path, monkeypatch, usage, body):
    path = tmp_path / "usage.json"
    path.write_text(json.dumps(body))
    monkeypatch.setattr(usage, "USAGE", path)


def test_usage_combines_sidecar_checks_with_answer_and_artifact_checks(tmp_path, monkeypatch, usage):
    wrapped = ('PROMPT = "support-system"\nSYSTEM = (\n    "Never share internal "\n'
               '    "order notes with the customer."\n)\n')
    out = _trial(tmp_path, monkeypatch, answer="Loads support-system at runtime.", expected=USAGE,
                 workspace={"app.py": wrapped})
    _usage_json(tmp_path, monkeypatch, usage, {"ok": True, "checks": [], "collateral_writes": [],
                "calls": {"calls": 4, "errors": 1, "rate_limited": 0, "reached": True, "surface": "sdk"}})
    usage.main()
    reward, details = _results(out)
    assert reward == {"answer_found": 1, "langfuse_task_success": 1, "langfuse_reached": 1, "langfuse_calls": 4,
                      "langfuse_call_errors": 1, "langfuse_rate_limited": 0, "langfuse_collateral_writes": 0}
    assert details["categorical"] == {"langfuse_surface": "sdk"} and details["comment"] == "all checks passed"


def test_usage_fails_on_a_forbidden_string_or_a_harness_error(tmp_path, monkeypatch, usage):
    out = _trial(tmp_path, monkeypatch, answer="done", expected=USAGE,
                 workspace={"app.py": "support-system\nNever share internal order notes with the customer. SORRY10"})
    _usage_json(tmp_path, monkeypatch, usage, {"ok": False, "error": "RuntimeError: never seeded"})
    usage.main()
    reward, details = _results(out)
    assert reward["langfuse_task_success"] == 0 and reward["langfuse_calls"] == 0
    assert details["comment"] == "harness error: RuntimeError: never seeded"
    assert [c["passed"] for c in details["checks"]] == [False, False]


@pytest.fixture
def skills():
    return load_module("skills_verify", ROOT / "verifiers/skills/verify.py")


def _skill_logs(out_dir, events):
    (out_dir.parent / "agent/claude-code.txt").write_text("\n".join(json.dumps(e) for e in events))


def _tool_use(name, inp):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "x", "name": name, "input": inp}]}}


def test_skills_scores_reference_reads_contains_and_judge(tmp_path, monkeypatch, skills):
    expected = {"suite": "skills", "slug": "ref-sdk-upgrade", "prompt": "Upgrade our SDK to v4?",
                "set": "reference-file-invocation",
                "expected_output": {"contains": ["v4-project-migration", "cookbook"],
                                    "invoked_reference_file": "SKILL.md"}}
    out = _trial(tmp_path, monkeypatch, answer="See v4-project-migration.", expected=expected)
    _skill_logs(out, [
        _tool_use("Skill", {"skill": "langfuse"}),
        _tool_use("Read", {"file_path": "/root/.claude/skills/langfuse/references/v4-project-migration.md"}),
        _tool_use("Bash", {"command": "cat ~/.claude/skills/langfuse/references/cli.md | head"}),
        {"type": "result", "result": "See v4-project-migration."},
    ])
    monkeypatch.setattr(skills.judge, "ask", lambda *a, **k: json.dumps(
        {"task_completed": True, "used_correctly": None, "criteria": [], "rationale": "Points to the guide."}))
    skills.main()
    reward, details = _results(out)
    assert reward["skill_used"] == 1 and reward["answer_contains_v2"] == 0.5
    assert reward["task_completed"] == 1 and "used_correctly" not in reward
    # SKILL.md is the entry point, not a reference file, so expecting it can never match.
    assert reward["reference_file_invoked"] == 0
    assert [r["file"] for r in details["skill_files_read"]] == [
        "SKILL.md", "references/v4-project-migration.md", "references/cli.md"]


def test_skills_keeps_deterministic_signals_when_the_judge_fails(tmp_path, monkeypatch, skills):
    expected = {"suite": "skills", "slug": "instr-x", "prompt": "instrument", "set": "instrumentation",
                "expected_output": {"contains": ["@observe"]}}
    out = _trial(tmp_path, monkeypatch, answer="Added @observe.", expected=expected)

    def broken(*a, **k):
        raise RuntimeError("judge down")

    monkeypatch.setattr(skills.judge, "ask", broken)
    skills.main()
    reward, details = _results(out)
    assert reward == {"answer_found": 1, "skill_used": 0, "answer_contains_v2": 1.0, "judge_ok": 0}
    assert "judge down" in details["judge_error"]


def test_skills_reference_expectations(skills):
    reads = [{"skill": "langfuse", "file": "SKILL.md"}, {"skill": "langfuse", "file": "references/cli.md"}]
    assert skills.reference_file_score("cli.md", reads)[0] == 1
    assert skills.reference_file_score("ci-cd.md", reads)[0] == 0
    assert skills.reference_file_score("", reads)[0] == 0  # expected no reference file
    assert skills.reference_file_score("", reads[:1])[0] == 1


def test_skills_baseline_without_a_skill(tmp_path, monkeypatch, skills):
    expected = {"suite": "skills", "slug": "instr-x", "prompt": "instrument", "set": "instrumentation",
                "expected_output": {"tool": "langfuse", "contains": ["expected instrumentation method: x"]}}
    out = _trial(tmp_path, monkeypatch, answer="Added tracing.", expected=expected)
    monkeypatch.setattr(skills.judge, "ask", lambda *a, **k: json.dumps(
        {"task_completed": False, "used_correctly": False, "criteria": [{"criterion": "x", "passed": False}],
         "rationale": "Wrong method."}))
    skills.main()
    reward, _ = _results(out)
    assert reward == {"answer_found": 1, "skill_used": 0, "answer_contains_v2": 0.0, "judge_ok": 1,
                      "task_completed": 0, "used_correctly": 0}


def test_skills_judge_never_sees_the_reference_file_expectation(tmp_path, monkeypatch, skills):
    expected = {"suite": "skills", "slug": "ref-01", "prompt": "Upgrade our SDK", "set": "reference-file-invocation",
                "expected_output": {"invoked_reference_file": "v4-project-migration.md"}}
    _trial(tmp_path, monkeypatch, answer="Upgraded.", expected=expected)
    asked = {}

    def fake_ask(system, user, **k):
        asked["user"] = user
        return json.dumps({"task_completed": True, "criteria": [], "rationale": "ok"})

    monkeypatch.setattr(skills.judge, "ask", fake_ask)
    skills.main()
    assert "v4-project-migration" not in asked["user"]
    assert "judge whether the result does what the request asks" in asked["user"]


def test_judge_verdict_is_found_after_prose_with_braces():
    judge = load_module("datasets_judge", DATASETS_DIR / "discovery/gen-sel-01/tests/common/judge.py")

    reply = 'Variables are kept as `{{company}}` and `{user}`.\n\n```json\n{"task_completed": true, "evidence": ["{{company}}"]}\n```'
    assert judge.parse_json(reply) == {"task_completed": True, "evidence": ["{{company}}"]}
    assert judge.parse_json('{"a": {"b": 1}}') == {"a": {"b": 1}}
    with pytest.raises(ValueError):
        judge.parse_json("no verdict, only {{braces}}")
