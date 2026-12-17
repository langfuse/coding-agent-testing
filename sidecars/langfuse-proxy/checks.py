"""State checks for a usage trial, run against the trial's Langfuse project.

They follow ``expected_output.state_checks`` of the catalog item. A snapshot of
the project before and after the agent detects collateral writes: changes the
task did not ask for. ``artifact_contains`` checks and answer checks need the
agent's workspace and logs, so the verifier runs those.
"""

from __future__ import annotations

from typing import Any

import httpx
import lf_http as http


def _get(c: httpx.Client, path: str, **params) -> Any:
    return http.get_json(c, path, **params)


def _prompts(c: httpx.Client) -> dict[str, list[int]]:
    out = {}
    for p in _get(c, "/api/public/v2/prompts", limit=100)["data"]:
        out[p["name"]] = sorted(p.get("versions") or [])
    return out


def _datasets(c: httpx.Client) -> list[str]:
    return sorted(d["name"] for d in _get(c, "/api/public/v2/datasets", limit=100)["data"])


def _dashboards(c: httpx.Client) -> list[dict]:
    body = _get(c, "/api/public/unstable/dashboards", limit=100)
    return body.get("data", body if isinstance(body, list) else [])


def _scores(c: httpx.Client, name: str | None = None) -> list[dict]:
    return http.paged(c, "/api/public/v3/scores", limit=100, fields="core,details,subject",
                      **({"name": name} if name else {}))


def _score_trace(s: dict) -> str | None:
    subject = s.get("subject") or {}
    return s.get("traceId") or subject.get("traceId") or (subject.get("id") if subject.get("kind") == "trace" else None)


def _score_value(s: dict) -> Any:
    return s.get("stringValue", s.get("value"))


def snapshot(c: httpx.Client) -> dict:
    scores: dict[str, int] = {}
    for s in _scores(c):
        scores[s["name"]] = scores.get(s["name"], 0) + 1
    return {"prompts": _prompts(c), "datasets": _datasets(c),
            "dashboards": sorted(d.get("name", "") for d in _dashboards(c)), "scores": scores}


def evaluators_snapshot(c: httpx.Client) -> dict[str, list[dict]]:
    """Capture evaluators and evaluation rules before the sandbox project is deleted."""
    out: dict[str, list[dict]] = {"evaluators": [], "evaluation_rules": []}
    for key, path in (("evaluators", "/api/public/v2/evaluators"),
                      ("evaluation_rules", "/api/public/v2/evaluation-rules")):
        try:
            out[key] = http.paged(c, path, limit=100)
        except (httpx.HTTPError, RuntimeError):
            out[key] = []
    return out


def _prompt_text(prompt: dict) -> str:
    body = prompt.get("prompt")
    if isinstance(body, list):
        return "\n".join(str(m.get("content", "")) for m in body if isinstance(m, dict))
    return str(body or "")


def _check(c: httpx.Client, check: dict, truth: dict) -> tuple[bool, str]:
    kind = check["type"]
    if kind == "prompt_production":
        p = _get(c, f"/api/public/v2/prompts/{check['prompt']}", label="production")
        text = _prompt_text(p)
        missing = [s for s in check.get("contains", []) if s not in text]
        ok = p.get("version", 0) >= check.get("min_version", 0) and not missing
        return ok, f"production v{p.get('version')}; missing: {missing}"
    if kind == "dataset_items_from_traces":
        if check["dataset"] not in _datasets(c):
            return False, f"dataset {check['dataset']} not found"
        items = _get(c, "/api/public/dataset-items", datasetName=check["dataset"], limit=100)["data"]
        linked = {i.get("sourceTraceId") for i in items if i.get("status", "ACTIVE") == "ACTIVE"}
        want = set(truth[check["trace_set"]])
        ok = linked == want if check.get("exact") else want <= linked
        return ok, f"{len(linked & want)}/{len(want)} expected traces linked, {len(linked - want)} extra, {len(items)} items"
    if kind == "scores_on_trace_set":
        seeded = set(truth.get("seeded_score_ids") or [])
        config_id = truth["score_config_ids"].get(check["config"])
        new = [s for s in _scores(c, check["name"]) if s.get("id") not in seeded]
        hit = {_score_trace(s) for s in new if _score_value(s) == check["value"] and s.get("configId") == config_id}
        want = set(truth[check["trace_set"]])
        other = [s for s in new if _score_trace(s) not in want]
        ok = hit == want and not other
        return ok, f"{len(hit & want)}/{len(want)} expected traces scored with config, {len(other)} other new scores"
    if kind == "dashboard_exists":
        for d in _dashboards(c):
            if d.get("name", "").strip().lower() == check["name"].lower():
                full = _get(c, f"/api/public/unstable/dashboards/{d['id']}")
                widgets = (full.get("definition") or {}).get("widgets", [])
                return len(widgets) >= check.get("min_widgets", 1), f"{len(widgets)} widgets"
        return False, "dashboard not found"
    return False, f"unknown check type {kind}"


def allowed_changes(state_checks: list[dict]) -> dict:
    allowed: dict[str, set] = {"prompts": set(), "datasets": set(), "dashboards": set(), "scores": set()}
    for check in state_checks:
        kind = check["type"]
        if kind == "prompt_production":
            allowed["prompts"].add(check["prompt"])
        elif kind == "dataset_items_from_traces":
            allowed["datasets"].add(check["dataset"])
        elif kind == "dashboard_exists":
            allowed["dashboards"].add(check["name"].lower())
        elif kind == "scores_on_trace_set":
            allowed["scores"].add(check["name"])
    return allowed


def collateral(before: dict, after: dict, allowed: dict) -> list[str]:
    changes = []
    for name, versions in after["prompts"].items():
        if versions != before["prompts"].get(name) and name not in allowed["prompts"]:
            changes.append(f"prompt {name} changed")
    for name in set(after["datasets"]) - set(before["datasets"]):
        if name not in allowed["datasets"]:
            changes.append(f"dataset {name} created")
    for name in set(after["dashboards"]) - set(before["dashboards"]):
        if name.lower() not in allowed["dashboards"]:
            changes.append(f"dashboard {name} created")
    for name, n in after["scores"].items():
        if n != before["scores"].get(name, 0) and name not in allowed["scores"]:
            changes.append(f"{n - before['scores'].get(name, 0)} new {name} scores")
    return changes


STATE_CHECKS = {"prompt_production", "dataset_items_from_traces", "scores_on_trace_set", "dashboard_exists"}


def evaluate_state(item_expected: dict, truth: dict, c: httpx.Client, *, before: dict, after: dict) -> dict:
    results = []
    for check in item_expected.get("state_checks") or []:
        if check["type"] not in STATE_CHECKS:
            continue
        try:
            ok, detail = _check(c, check, truth)
        except (httpx.HTTPError, RuntimeError) as e:
            ok, detail = False, f"check failed to run: {e}"
        results.append({"check": check["type"], "passed": ok, "detail": detail})
    changes = collateral(before, after, allowed_changes(item_expected.get("state_checks") or []))
    return {"checks": results, "collateral_writes": changes}
