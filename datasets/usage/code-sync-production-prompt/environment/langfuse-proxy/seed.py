"""Seed a sandbox project with the support-desk-v1 fixture and wait until it is queryable."""

from __future__ import annotations

import datetime as dt
import time
import uuid

import httpx
import lf_http as http
import support_desk_v1 as fx
from project import SandboxProject


def _observation_count(c: httpx.Client, since: dt.datetime) -> int:
    return len(http.paged(c, "/api/public/v2/observations", limit=1000, fields="core",
                          fromStartTime=since.isoformat()))


def _score_count(c: httpx.Client) -> int:
    return len(http.paged(c, "/api/public/v3/scores", limit=100))


def seed(project: SandboxProject, *, now: dt.datetime | None = None, timeout_s: int = 300) -> dict:
    """Seed the project and return the fixture's ground truth plus seeded ids."""
    now = now or dt.datetime.now(dt.UTC)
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
        # Poll gently: every throwaway project shares the organization's rate limits.
        time.sleep(20)
        while _observation_count(c, since) < fixture.observation_count:
            if time.monotonic() > deadline:
                raise TimeoutError("fixture observations did not become queryable in time")
            time.sleep(15)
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
