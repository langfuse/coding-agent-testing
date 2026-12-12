"""run_suite.py: the Modal secret carries the gateway and organization keys."""

import json
import subprocess
import sys

import pytest
import run_suite

SCRIPT = run_suite.ROOT / "scripts/run_suite.py"
KEYS = ("LANGFUSE_GATEWAY_KEY", "LANGFUSE_GATEWAY_HOST",
        "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL", "MODAL_ORG_SECRET",
        "RESULTS_LANGFUSE_PUBLIC_KEY", "RESULTS_LANGFUSE_SECRET_KEY")


@pytest.fixture()
def env(monkeypatch):
    for var in KEYS:
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def test_one_gateway_key_for_every_model_and_the_judge(env):
    assert run_suite.gateway() == "https://gateway.cloud.langfuse.com"
    assert run_suite.gateway_key() == ""  # on Modal: the Modal secret's LANGFUSE_GATEWAY_KEY
    env.setenv("LANGFUSE_GATEWAY_KEY", "sk-lf-local")
    env.setenv("LANGFUSE_GATEWAY_HOST", "https://us.gateway.cloud.langfuse.com/")
    assert run_suite.gateway_key() == "sk-lf-local"
    assert run_suite.gateway() == "https://us.gateway.cloud.langfuse.com"


def dry_run(*args: str) -> dict:
    out = subprocess.run([sys.executable, str(SCRIPT), *args, "--dry-run", "--job-name", "test-run-suite"],
                         capture_output=True, text=True, check=True).stdout
    assert "test-run-suite" in out
    path = run_suite.ROOT / "build/configs/test-run-suite.json"
    try:
        return json.loads(path.read_text())
    finally:
        path.unlink()


def test_every_dataset_gets_the_modal_secret(env):
    for args in (["discovery"], ["usage", "--access", "env"]):
        cfg = dry_run(*args)
        assert cfg["environment"]["kwargs"]["secrets"] == ["agent-testing"], args
    env.setenv("MODAL_ORG_SECRET", "my-secret")
    assert dry_run("discovery")["environment"]["kwargs"]["secrets"] == ["my-secret"]
    assert "kwargs" not in dry_run("discovery", "--env", "docker")["environment"]


def test_a_langfuse_pr_points_mcp_cost_at_its_preview(env):
    out = subprocess.run([sys.executable, str(SCRIPT), "mcp-cost", "--langfuse-pr", "123", "--dry-run"],
                         capture_output=True, text=True, check=True).stdout
    job = out.split("job ")[1].split(":")[0]
    (run_suite.ROOT / "build/configs" / f"{job}.json").unlink()
    assert job.startswith("mcp-cost-claude-code-pr123-live-")
    assert "Langfuse PR 123: https://pr-123.preview.langfuse.com" in out
    refused = subprocess.run([sys.executable, str(SCRIPT), "discovery", "--langfuse-pr", "123", "--dry-run"],
                             capture_output=True, text=True, check=False)
    assert refused.returncode != 0 and "--langfuse-pr" in refused.stderr
