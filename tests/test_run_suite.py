"""run_suite.py: the Modal secret carries the gateway and organization keys."""

import json
import subprocess
import sys

import pytest
import run_suite

SCRIPT = run_suite.ROOT / "scripts/run_suite.py"
KEYS = ("LANGFUSE_GATEWAY_KEY", "LANGFUSE_GATEWAY_HOST", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
        "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL", "MODAL_ORG_SECRET",
        "RESULTS_LANGFUSE_PUBLIC_KEY", "RESULTS_LANGFUSE_SECRET_KEY")


@pytest.fixture()
def env(monkeypatch):
    for var in KEYS:
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def test_on_modal_without_a_local_key_the_gateway_key_comes_from_the_secret(env):
    assert run_suite.anthropic_route("langfuse-org") == ("https://gateway.cloud.langfuse.com/anthropic", "")
    assert run_suite.anthropic_route(None) == ("https://api.anthropic.com", "")
    env.setenv("LANGFUSE_GATEWAY_KEY", "sk-lf-local")
    assert run_suite.anthropic_route("langfuse-org")[1] == "sk-lf-local"  # a local key still wins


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
        assert cfg["environment"]["kwargs"]["secrets"] == ["langfuse-org"], args
    env.setenv("MODAL_ORG_SECRET", "my-secret")
    assert dry_run("discovery")["environment"]["kwargs"]["secrets"] == ["my-secret"]
    assert "kwargs" not in dry_run("discovery", "--env", "docker")["environment"]
