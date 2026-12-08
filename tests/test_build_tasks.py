import json
import re
import tomllib

import build_tasks
import pytest
from conftest import ROOT

VENDORS = re.compile(
    r"\b(langfuse|langsmith|braintrust|promptfoo|ragas|deepeval|helicone|phoenix|inspect[ -]ai|pydantic[ -]evals)\b",
    re.IGNORECASE,
)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("tasks")
    for suite in build_tasks.SUITES:
        build_tasks.build_suite(suite, out)
    return out


@pytest.mark.parametrize("suite", build_tasks.SUITES)
def test_one_task_per_item_with_verbatim_prompt(built, suite):
    for set_name in build_tasks.sets(suite):
        catalog = build_tasks.load_catalog(suite, set_name)
        root = built / suite / set_name if set_name else built / suite
        tasks = {p.name: p for p in root.iterdir()}
        assert len(tasks) == len(catalog["items"])
        for item in catalog["items"]:
            task = tasks[item["metadata"]["slug"]]
            assert (task / "instruction.md").read_text().strip() == item["input"]["prompt"].strip()
            config = tomllib.loads((task / "task.toml").read_text())
            assert config["metadata"]["item_id"] == item["id"]
            assert config["verifier"]["environment_mode"] == "separate"
            assert (task / "tests/Dockerfile").exists() and (task / "tests/verify.py").exists()
            assert json.loads((task / "tests/expected.json").read_text())["slug"] == item["metadata"]["slug"]


def test_trial_names_stay_unique_across_skill_sets():
    slugs = [
        i["metadata"]["slug"]
        for s in build_tasks.sets("skills")
        for i in build_tasks.load_catalog("skills", s)["items"]
    ]
    assert len(slugs) == len(set(slugs)) == 93


def test_discovery_containers_are_vendor_neutral(built):
    for task in (built / "discovery").iterdir():
        assert not VENDORS.search((task / "environment/Dockerfile").read_text())
        assert not VENDORS.search((task / "instruction.md").read_text())
        for path in (task / "environment/app").rglob("*"):
            if path.is_file():
                assert not VENDORS.search(path.read_text(errors="ignore")), path


def test_discovery_gets_the_judge_and_no_langfuse_sidecar(built):
    task = built / "discovery/gen-sel-01"
    cfg = tomllib.loads((task / "task.toml").read_text())
    assert cfg["verifier"]["env"]["JUDGE_API_KEY"] == "${JUDGE_API_KEY}"
    assert "collect" not in cfg["verifier"]
    assert "langfuse:" not in (task / "environment/docker-compose.yaml").read_text()
    assert not (task / "environment/langfuse-proxy").exists()
    expected = json.loads((task / "tests/expected.json").read_text())
    assert expected["success_criteria"] and "expected_output" not in expected


def test_fixtures_have_no_credentials_or_symlinks():
    for path in (ROOT / "fixtures/workspaces").rglob("*"):
        assert not path.is_symlink(), path
        if path.name.startswith(".env"):
            # Only skills fixtures ship .env files, and only with labelled placeholder keys.
            assert path.is_relative_to(ROOT / "fixtures/workspaces/skills"), path
            text = path.read_text()
            assert "PLACEHOLDERS" in text and "pk-lf-1111" in text, path


def test_compose_vars_reach_modal_dind(built):
    # Harbor's Modal DinD backend forwards host env vars only for ${VAR} and
    # ${VAR:-default} references, so ${VAR:?msg} would leave keys unset.
    for compose_path in built.rglob("environment/docker-compose.yaml"):
        compose = compose_path.read_text()
        assert not re.search(r"\$\{[A-Za-z_][A-Za-z0-9_]*:?\?", compose), compose_path
        assert "${MODEL_PROXY_ANTHROPIC_KEY:-}" in compose


def test_skills_verifier_gets_the_judge_and_usage_gets_the_langfuse_sidecar(built):
    skills_cfg = tomllib.loads((built / "skills/prompt-migration/pm-01/task.toml").read_text())
    assert skills_cfg["verifier"]["env"]["JUDGE_API_KEY"] == "${JUDGE_API_KEY}"

    usage = built / "usage/debug-refund-failures"
    cfg = tomllib.loads((usage / "task.toml").read_text())
    assert cfg["verifier"]["collect"] == [
        {"service": "langfuse", "command": "python /srv/server.py collect", "timeout_sec": 600.0}
    ]
    assert {"source": "/harness/out", "service": "langfuse", "destination": "harness"} in cfg["artifacts"]
    assert "JUDGE_API_KEY" not in (usage / "task.toml").read_text()
    proxy = usage / "environment/langfuse-proxy"
    assert (proxy / "support_desk_v1.py").exists()
    assert json.loads((proxy / "task.json").read_text())["slug"] == "debug-refund-failures"


def test_the_agent_image_copies_only_the_workspace(built):
    # Everything else in environment/ (sidecars, the item's checks) stays out of the agent's container.
    for dockerfile in built.glob("*/**/environment/Dockerfile"):
        copies = re.findall(r"^COPY\s+(.+)$", dockerfile.read_text(), re.MULTILINE)
        assert copies == ["app/ /app/"], dockerfile


def test_fixture_manifest_lists_the_original_workspace(built):
    task = built / "skills/instrumentation/instr-nextjs-vercel-ai-sdk"
    manifest = json.loads((task / "tests/fixture_manifest.json").read_text())
    assert "package.json" in manifest and all(len(v) == 64 for v in manifest.values())


def test_skills_tasks_get_an_empty_langfuse_project_and_the_judge(built):
    task = built / "skills/prompt-migration/pm-01"
    cfg = tomllib.loads((task / "task.toml").read_text())
    assert cfg["verifier"]["env"]["JUDGE_MODEL"] == "${JUDGE_MODEL:-claude-sonnet-5-5}"
    assert cfg["verifier"]["collect"][0]["service"] == "langfuse"
    assert "SEED_FIXTURE: none" in (task / "environment/docker-compose.yaml").read_text()
    assert "rubric" in json.loads((task / "tests/expected.json").read_text())["expected_output"]
    assert (task / "environment/app/app.py").exists()
