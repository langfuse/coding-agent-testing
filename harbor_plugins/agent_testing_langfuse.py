"""Send each trial to Langfuse with the Langfuse plugin for Harbor, set up for these datasets.

The plugin ([harbor-langfuse](https://github.com/langfuse/harbor-observability-plugin)) sends a
trial's agent trajectory as one trace, a job as an experiment run per agent and model, and each
verifier reward as a score on the trace. This subclass sets what the datasets need:

  credentials   LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_BASE_URL (default
                https://cloud.langfuse.com); run_suite.py passes them as RESULTS_LANGFUSE_* on Modal,
                where the LANGFUSE_* names are kept for the Modal secret.
  project       RESULTS_LANGFUSE_PROJECT_ID (or LANGFUSE_PROJECT_ID): for an organization key, the
                project the results go to, sent as the langfuse-project-id header on every request.
                Without keys, placeholder keys are sent, for a proxy that adds the real organization
                key, and the project defaults to code-agent-testing (DEFAULT_RESULTS_PROJECT_ID).
                Set RESULTS_LANGFUSE_PROJECT_ID=none to send nothing.
  environment   HARBOR_TRACE_ENVIRONMENT, default agent-testing
  metadata      HARBOR_TRACE_METADATA ("k:v,k:v", set by run_suite.py: job, dataset
                (key harbor_suite), set, agent, access, skill) on the trace, the run and the scores;
                dataset, set and agent as tags
  dataset       the Langfuse dataset agent-testing/<dataset>, so runs compare task by task across jobs
  scores        the comment in details.json on the reward scores, and details.json's categorical
                metrics as CATEGORICAL scores

    PYTHONPATH=harbor_plugins harbor run ... --plugin agent_testing_langfuse:AgentTestingLangfusePlugin
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from harbor.models.job.plugin import BaseJobPlugin
from harbor_langfuse import LangfusePlugin
from harbor_langfuse.client import LangfuseClient
from harbor_langfuse.export import parse_metadata

TAG_KEYS = ("harbor_suite", "harbor_set", "harbor_agent")
PLACEHOLDER_KEYS = ("pk-lf-placeholder", "sk-lf-placeholder")
# Langfuse project code-agent-testing: where results go when a proxy adds the organization key.
DEFAULT_RESULTS_PROJECT_ID = "cmq89cdm501bvad0d3ffeadia"
OFF = ("none", "off", "false", "0")


def _has_keys() -> bool:
    return any(os.getenv(p + "PUBLIC_KEY") and os.getenv(p + "SECRET_KEY") for p in ("RESULTS_LANGFUSE_", "LANGFUSE_"))


def _explicit_project_id() -> str:
    return (os.getenv("RESULTS_LANGFUSE_PROJECT_ID") or os.getenv("LANGFUSE_PROJECT_ID") or "").strip()


def results_off() -> bool:
    """RESULTS_LANGFUSE_PROJECT_ID=none: send nothing, whatever keys are set."""
    return _explicit_project_id().lower() in OFF


def results_project_id() -> str | None:
    """Project for an organization key: Langfuse needs it on every request of such a key.

    An explicit RESULTS_LANGFUSE_PROJECT_ID (or LANGFUSE_PROJECT_ID) wins; "none" turns it off.
    Without one, keys set here are taken as a project key (no project ID), and without keys the
    proxy's organization key sends to DEFAULT_RESULTS_PROJECT_ID.
    """
    value = _explicit_project_id()
    if results_off():
        return None
    if value:
        return value
    return None if _has_keys() else DEFAULT_RESULTS_PROJECT_ID


def results_credentials() -> tuple[str, str, str] | None:
    """(base URL, public key, secret key) of the project traces and scores go to."""
    if results_off():
        return None
    for prefix in ("RESULTS_LANGFUSE_", "LANGFUSE_"):
        pk, sk = os.getenv(prefix + "PUBLIC_KEY"), os.getenv(prefix + "SECRET_KEY")
        if pk and sk:
            return (os.getenv(prefix + "BASE_URL") or "https://cloud.langfuse.com").rstrip("/"), pk, sk
    if results_project_id():  # the organization key is added by a proxy on the way out
        base = os.getenv("RESULTS_LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_BASE_URL") or "https://cloud.langfuse.com"
        return base.rstrip("/"), *PLACEHOLDER_KEYS
    return None


class ProjectLangfuseClient(LangfuseClient):
    """LangfuseClient that names the project on every request, as organization keys require."""

    def __init__(self, base_url: str, public_key: str, secret_key: str, project_id: str):
        super().__init__(base_url, public_key, secret_key)
        self.project_id = project_id

    def _request(self, method: str, path: str, data: bytes | None, headers: dict, attempts: int = 4) -> bytes:
        return super()._request(method, path, data, {"langfuse-project-id": self.project_id, **headers}, attempts)


def _details(trial_dir: Path) -> dict:
    try:
        return json.loads((trial_dir / "verifier" / "details.json").read_text())
    except (OSError, ValueError):
        return {}


class AgentTestingLangfusePlugin(LangfusePlugin):
    def __init__(self, *, environment: str | None = None, dataset: str | None = None, **kwargs):
        creds = results_credentials()
        metadata = parse_metadata(os.getenv("HARBOR_TRACE_METADATA", ""))
        self._enabled = creds is not None
        if not self._enabled:
            BaseJobPlugin.__init__(self, **kwargs)
            return
        base_url, public_key, secret_key = creds
        suite = metadata.get("harbor_suite")
        super().__init__(
            base_url=base_url, public_key=public_key, secret_key=secret_key,
            environment=environment or os.getenv("HARBOR_TRACE_ENVIRONMENT") or "agent-testing",
            metadata=metadata,
            dataset=dataset or os.getenv("HARBOR_LANGFUSE_DATASET") or (f"agent-testing/{suite}" if suite else None),
            tags=[metadata[k] for k in TAG_KEYS if metadata.get(k)], **kwargs)
        if project_id := results_project_id():
            self._client = ProjectLangfuseClient(base_url, public_key, secret_key, project_id)

    async def on_job_start(self, job) -> None:
        if not self._enabled:
            print("AgentTestingLangfusePlugin: RESULTS_LANGFUSE_PROJECT_ID=none; nothing is sent",
                  file=sys.stderr, flush=True)
            return
        await super().on_job_start(job)

    async def on_job_end(self, job_result) -> None:
        if self._enabled:
            await super().on_job_end(job_result)

    def score_comment(self, trial_dir: Path) -> str | None:
        comment = _details(trial_dir).get("comment")
        return str(comment)[:3000] if comment else super().score_comment(trial_dir)

    def extra_scores(self, trial_dir: Path) -> list[dict]:
        details = _details(trial_dir)
        comment = details.get("comment")
        out = []
        for name, value in (details.get("categorical") or {}).items():
            if value is not None:
                score = {"name": name, "value": str(value), "dataType": "CATEGORICAL"}
                if comment:
                    score["comment"] = str(comment)[:3000]
                out.append(score)
        return out
