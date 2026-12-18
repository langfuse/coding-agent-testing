"""Seed a sandbox project with a deterministic Langfuse fixture and wait until it is queryable."""

from __future__ import annotations

import datetime as dt
import os
import time
import uuid

import httpx
import lf_http as http
import support_desk_v1 as fx
import trace_evaluators_v1 as teval
from project import SandboxProject


def _observation_count(c: httpx.Client, since: dt.datetime) -> int:
    return len(http.paged(c, "/api/public/v2/observations", limit=1000, fields="core",
                          fromStartTime=since.isoformat()))


def _score_count(c: httpx.Client) -> int:
    return len(http.paged(c, "/api/public/v3/scores", limit=100))


def _gateway_urls() -> tuple[str, str]:
    host = (os.environ.get("LANGFUSE_GATEWAY_HOST") or "").strip().rstrip("/")
    if host:
        return f"{host}/openai/v1", f"{host}/anthropic"
    openai_url = (
        os.environ.get("MODEL_PROXY_OPENAI_URL") or "https://gateway.cloud.langfuse.com/openai"
    ).rstrip("/")
    anthropic_url = (
        os.environ.get("MODEL_PROXY_ANTHROPIC_URL") or "https://gateway.cloud.langfuse.com/anthropic"
    ).rstrip("/")
    openai_base = openai_url if openai_url.endswith("/v1") else f"{openai_url}/v1"
    return openai_base, anthropic_url


def _ensure_llm_connections(c: httpx.Client) -> None:
    """Provision gateway-backed LLM connections so llm_as_judge evaluators validate in sandbox projects."""
    key = os.environ.get("LANGFUSE_GATEWAY_KEY", "").strip()
    if not key:
        return
    openai_base, anthropic_base = _gateway_urls()
    existing = {row.get("provider") for row in (http.get_json(c, "/api/public/llm-connections").get("data") or [])}
    for provider, adapter, base_url in (
        ("openai", "openai", openai_base),
        ("anthropic", "anthropic", anthropic_base),
    ):
        if provider not in existing:
            http.request(c, "PUT", "/api/public/llm-connections", json={
                "provider": provider,
                "adapter": adapter,
                "secretKey": key,
                "baseURL": base_url,
                "withDefaultModels": True,
            })


def _wait_for_observations(c: httpx.Client, expected_count: int, since: dt.datetime, deadline: float) -> None:
    # Poll gently: every throwaway project shares the organization's rate limits.
    time.sleep(20)
    while _observation_count(c, since) < expected_count:
        if time.monotonic() > deadline:
            raise TimeoutError("fixture observations did not become queryable in time")
        time.sleep(15)


def _seed_trace_evaluators(
    project: SandboxProject, fixture_name: str, now: dt.datetime, timeout_s: int
) -> dict:
    fixture = teval.build(fixture_name, now)
    deadline = time.monotonic() + timeout_s
    since = now - dt.timedelta(days=60)
    with project.client() as c:
        if fixture.ensure_llm_connection:
            _ensure_llm_connections(c)
        for body in teval.otlp_batches(fixture.traces):
            r = http.request(c, "POST", "/api/public/otel/v1/traces", json=body,
                             headers={"x-langfuse-ingestion-version": "4"})
            if int((r.json() or {}).get("partialSuccess", {}).get("rejectedSpans", 0) or 0):
                raise RuntimeError(f"OTLP rejected spans while seeding: {r.text[:300]}")
        _wait_for_observations(c, fixture.observation_count, since, deadline)
    return fixture.truth | {"observation_count": fixture.observation_count, "score_count": 0}


def seed(
    project: SandboxProject,
    fixture_name: str = "support-desk-v1",
    *,
    now: dt.datetime | None = None,
    timeout_s: int = 300,
) -> dict:
    """Seed the project and return the fixture's ground truth plus seeded ids."""
    now = now or dt.datetime.now(dt.UTC)
    if fixture_name in teval.FIXTURES:
        return _seed_trace_evaluators(project, fixture_name, now, timeout_s)
    if fixture_name != fx.FIXTURE:
        raise ValueError(f"unknown seed fixture {fixture_name!r}")

    fixture = fx.build(now)
    with project.client() as c:
        configs = {}
        for cfg in fx.SCORE_CONFIGS:
            configs[cfg["name"]] = http.request(c, "POST", "/api/public/score-configs", json=cfg).json()["id"]
        for name, versions, kind in (("support-system", fx.SUPPORT_SYSTEM, "chat"),
                                     ("refund-policy", fx.REFUND_POLICY, "text"),
                                     ("triage-classifier", fx.TRIAGE, "text")):
            for text, labels in versions:
                prompt = [{"role": "system", "content": text}] if kind == "chat" else text
                http.request(c, "POST", "/api/public/v2/prompts",
                             json={"name": name, "type": kind, "prompt": prompt, "labels": labels})
        for body in fx.otlp_batches(fixture.traces):
            r = http.request(c, "POST", "/api/public/otel/v1/traces", json=body,
                             headers={"x-langfuse-ingestion-version": "4"})
            if int((r.json() or {}).get("partialSuccess", {}).get("rejectedSpans", 0) or 0):
                raise RuntimeError(f"OTLP rejected spans while seeding: {r.text[:300]}")
        since = now - dt.timedelta(days=60)
        deadline = time.monotonic() + timeout_s
        _wait_for_observations(c, fixture.observation_count, since, deadline)
        # One batched ingestion request (tracing rate-limit bucket) instead of one
        # General API call per score.
        batch = []
        for t in fixture.traces:
            for s in t.scores:
                # Langfuse stores a score's time from the event envelope, not the body,
                # so the envelope must carry the fixture's timestamp.
                batch.append({"id": str(uuid.uuid4()), "type": "score-create", "timestamp": s["timestamp"].isoformat(),
                              "body": {"id": str(uuid.uuid4()), "traceId": t.trace_id, "name": s["name"],
                                       "value": s["value"], "dataType": s["dataType"],
                                       "configId": configs[s["name"]], "environment": t.environment,
                                       "timestamp": s["timestamp"].isoformat()}})
        r = http.request(c, "POST", "/api/public/ingestion", json={"batch": batch}).json()
        if r.get("errors"):
            raise RuntimeError(f"score ingestion rejected {len(r['errors'])} scores: {str(r['errors'])[:300]}")
        score_ids = [e["body"]["id"] for e in batch]
        time.sleep(10)
        while _score_count(c) < len(batch):
            if time.monotonic() > deadline:
                raise TimeoutError("fixture scores did not become queryable in time")
            time.sleep(15)
    return fixture.truth | {"score_config_ids": configs, "seeded_score_ids": score_ids,
                            "observation_count": fixture.observation_count, "score_count": len(batch)}
