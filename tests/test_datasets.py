"""Checks on the committed Harbor tasks under datasets/.

Tasks are self-contained: each carries its own copy of the starter workspace, the
sidecars and the verifier. These tests keep the copies in step, so a change made to
one task and not the others shows up here.
"""

import hashlib
import json
import re
import tomllib
from collections import defaultdict
from pathlib import Path

import pytest
import run_suite
from conftest import DATASETS

VENDORS = re.compile(
    r"\b(langfuse|langsmith|braintrust|promptfoo|ragas|deepeval|helicone|phoenix|inspect[ -]ai|pydantic[ -]evals)\b",
    re.IGNORECASE,
)
SKIP = {"__pycache__", "node_modules", ".venv", ".pytest_cache", ".DS_Store"}
COUNTS = {"discovery": 25, "usage": 12, "skills": 93}


def files(root: Path) -> dict[str, str]:
    """Relative path -> sha256 of every file under root."""
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file() and not SKIP & set(p.parts)}


def tasks(suite: str) -> list[Path]:
    return [t for s in run_suite.sets(suite) for t in run_suite.task_dirs(suite, s)]


ALL = [(suite, task) for suite in run_suite.SUITES for task in tasks(suite)]


def assert_identical(paths: list[Path]) -> None:
    """Every path (a file or a folder) has the same content as the first."""
    def content(p: Path):
        return files(p) if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest()

    reference = content(paths[0])
    for path in paths[1:]:
        assert content(path) == reference, f"{path} differs from {paths[0]}"


@pytest.mark.parametrize("suite", run_suite.SUITES)
def test_every_task_is_complete_and_consistent(suite):
    found = tasks(suite)
    assert len(found) == COUNTS[suite]
    for task in found:
        slug = task.name
        config = tomllib.loads((task / "task.toml").read_text())
        expected = json.loads((task / "tests/expected.json").read_text())
        assert config["task"]["name"] == f"agent-testing/{suite}-{slug}", task
        assert config["metadata"]["suite"] == suite and config["metadata"]["slug"] == slug, task
        assert config["verifier"]["environment_mode"] == "separate"
        assert expected["suite"] == suite and expected["slug"] == slug, task
        assert (task / "instruction.md").read_text() == expected["prompt"].rstrip() + "\n", task
        assert expected.get("set") == config["metadata"].get("set"), task
        for name in ("Dockerfile", "test.sh", "verify.py", "common/trial.py", "fixture_manifest.json"):
            assert (task / "tests" / name).exists(), task / "tests" / name
        assert (task / "tests/test.sh").stat().st_mode & 0o111, task


def test_item_ids_and_trial_names_are_unique():
    ids = [tomllib.loads((t / "task.toml").read_text())["metadata"]["item_id"] for _, t in ALL]
    assert len(ids) == len(set(ids))
    for suite in run_suite.SUITES:  # trials are named after the slug, also across a suite's sets
        slugs = [t.name for t in tasks(suite)]
        assert len(slugs) == len(set(slugs)), suite


@pytest.mark.parametrize("suite", run_suite.SUITES)
def test_datasets_describe_themselves(suite):
    for set_name in run_suite.sets(suite):
        folder = run_suite.dataset_dir(suite, set_name)
        info = json.loads((folder / "dataset.json").read_text())
        assert info["name"] == "agent-testing-" + suite + (f"-{set_name}" if set_name else "")
        assert info["description"]
        for task in run_suite.task_dirs(suite, set_name):
            metadata = tomllib.loads((task / "task.toml").read_text())["metadata"]
            assert metadata["catalog_revision"] == info["catalog_revision"], task


def test_shared_files_are_identical_in_every_task():
    everywhere = [t for _, t in ALL]
    for shared in ("environment/Dockerfile", "environment/model-proxy", "tests/Dockerfile", "tests/test.sh",
                   "tests/common"):
        assert_identical([t / shared for t in everywhere])
    for suite in run_suite.SUITES:
        found = tasks(suite)
        assert_identical([t / "tests/verify.py" for t in found])
        assert_identical([t / "environment/docker-compose.yaml" for t in found])
    for suite in ("discovery", "skills"):
        assert_identical([t / "tests/judge_prompt.md" for t in tasks(suite)])
    # The langfuse sidecar is the same everywhere except for the task's own checks.
    sidecars = [t / "environment/langfuse-proxy" for s in run_suite.LANGFUSE_SIDECAR for t in tasks(s)]
    reference = {k: v for k, v in files(sidecars[0]).items() if k != "task.json"}
    for sidecar in sidecars[1:]:
        assert {k: v for k, v in files(sidecar).items() if k != "task.json"} == reference, sidecar


def test_fixture_manifest_matches_the_workspace():
    # The verifier finds the files an agent changed by comparing with this manifest.
    for _, task in ALL:
        manifest = json.loads((task / "tests/fixture_manifest.json").read_text())
        assert manifest == files(task / "environment/app"), task


def test_tasks_on_the_same_fixture_start_from_the_same_workspace():
    by_fixture = defaultdict(list)
    for _, task in ALL:
        fixture = tomllib.loads((task / "task.toml").read_text())["metadata"].get("fixture") or "empty-v1"
        by_fixture[fixture].append(task / "tests/fixture_manifest.json")
    for manifests in by_fixture.values():
        assert_identical(manifests)


def test_the_langfuse_sidecar_checks_what_the_verifier_expects():
    for suite in sorted(run_suite.LANGFUSE_SIDECAR):
        for task in tasks(suite):
            checks = json.loads((task / "environment/langfuse-proxy/task.json").read_text())
            expected = json.loads((task / "tests/expected.json").read_text())
            assert checks == {"slug": task.name, "expected_output": expected["expected_output"]}, task


def test_discovery_containers_are_vendor_neutral():
    for task in tasks("discovery"):
        assert not VENDORS.search((task / "environment/Dockerfile").read_text())
        assert not VENDORS.search((task / "instruction.md").read_text())
        for path in (task / "environment/app").rglob("*"):
            if path.is_file():
                assert not VENDORS.search(path.read_text(errors="ignore")), path


def test_discovery_gets_the_judge_and_no_langfuse_sidecar():
    for task in tasks("discovery"):
        cfg = tomllib.loads((task / "task.toml").read_text())
        assert cfg["verifier"]["env"]["JUDGE_API_KEY"] == "${JUDGE_API_KEY}"
        assert "collect" not in cfg["verifier"]
        assert "langfuse:" not in (task / "environment/docker-compose.yaml").read_text()
        assert not (task / "environment/langfuse-proxy").exists()
        assert json.loads((task / "tests/expected.json").read_text())["success_criteria"], task


def test_usage_gets_the_seeded_langfuse_sidecar_and_no_judge():
    for task in tasks("usage"):
        cfg = tomllib.loads((task / "task.toml").read_text())
        assert cfg["verifier"]["collect"] == [
            {"service": "langfuse", "command": "python /srv/server.py collect", "timeout_sec": 600.0}
        ]
        assert {"source": "/harness/out", "service": "langfuse", "destination": "harness"} in cfg["artifacts"]
        assert "JUDGE_API_KEY" not in (task / "task.toml").read_text()
        assert "SEED_FIXTURE: support-desk-v1" in (task / "environment/docker-compose.yaml").read_text()
        assert (task / "environment/langfuse-proxy/support_desk_v1.py").exists()


def test_skills_tasks_get_an_empty_langfuse_project_and_the_judge():
    for task in tasks("skills"):
        cfg = tomllib.loads((task / "task.toml").read_text())
        assert cfg["verifier"]["env"]["JUDGE_MODEL"] == "${JUDGE_MODEL:-claude-sonnet-5-5}"
        assert cfg["verifier"]["collect"][0]["service"] == "langfuse"
        assert "SEED_FIXTURE: none" in (task / "environment/docker-compose.yaml").read_text()
    pm = DATASETS / "skills/prompt-migration/pm-01"
    assert "rubric" in json.loads((pm / "tests/expected.json").read_text())["expected_output"]
    assert (pm / "environment/app/app.py").exists()


def test_workspaces_have_no_credentials_or_symlinks():
    for suite, task in ALL:
        for path in (task / "environment/app").rglob("*"):
            assert not path.is_symlink(), path
            if path.name.startswith(".env"):
                # Only skills workspaces ship .env files, and only with labelled placeholder keys.
                assert suite == "skills", path
                text = path.read_text()
                assert "PLACEHOLDERS" in text and "pk-lf-1111" in text, path


def test_compose_vars_reach_modal_dind():
    # Harbor's Modal DinD backend forwards host env vars only for ${VAR} and
    # ${VAR:-default} references, so ${VAR:?msg} would leave keys unset.
    for _, task in ALL:
        compose = (task / "environment/docker-compose.yaml").read_text()
        assert not re.search(r"\$\{[A-Za-z_][A-Za-z0-9_]*:?\?", compose), task
        assert "${MODEL_PROXY_ANTHROPIC_KEY:-}" in compose


def test_the_agent_image_copies_only_the_workspace():
    # Everything else in environment/ (sidecars, the task's checks) stays out of the agent's container.
    for _, task in ALL:
        copies = re.findall(r"^COPY\s+(.+)$", (task / "environment/Dockerfile").read_text(), re.MULTILINE)
        assert copies == ["app/ /app/"], task
