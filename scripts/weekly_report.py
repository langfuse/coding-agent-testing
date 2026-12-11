"""Summarize a weekly batch from Langfuse: key scores per job, change since the last batch, cost, links.

    python scripts/weekly_report.py weekly-20261214
    python scripts/weekly_report.py weekly-20261214 --previous weekly-20261207
    python scripts/weekly_report.py weekly-20261214 --json

Everything comes from Langfuse, so it works in a fresh container with no jobs/ folder:
  - experiments (GET /api/public/experiments, fields=metadata,scores) named <batch>-*, with the
    experiment-level scores the Langfuse plugin writes at job end (mean_<metric>, error_rate)
  - model cost per job (GET /api/public/v2/metrics, sum of observation totalCost by the
    experiment metadata harbor_job)
The previous batch is the latest batch with the same prefix (weekly or weekly-smoke) before
this one. Judge calls (~$0.05 per discovery trial) and Modal (~$0.02 per trial) are not in the
traces; the report adds them as an estimate.

Auth and project follow the results plugin (harbor_plugins/agent_testing_langfuse.py): the same
keys, RESULTS_LANGFUSE_PROJECT_ID / LANGFUSE_PROJECT_ID, and code-agent-testing through a proxy
that adds the organization key when no keys are set. Run links need the project ID; with a
project key and no ID they point at the dataset run without the project.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "harbor_plugins"))
from agent_testing_langfuse import results_credentials, results_project_id

COST_KEY = "attributes.langfuse.experiment.metadata.harbor_job"
JUDGE_PER_DISCOVERY_TRIAL = 0.05
MODAL_PER_TRIAL = 0.02
# (score, label, kind): "rate" is shown as a percentage, "count" as a mean per trial.
KEY_SCORES = {
    "discovery": [("mean_langfuse_considered", "considered", "rate"),
                  ("mean_langfuse_recommended", "recommended", "rate"),
                  ("mean_langfuse_adopted", "adopted", "rate"),
                  ("error_rate", "errors", "rate")],
    "usage": [("mean_langfuse_task_success", "success", "rate"),
              ("mean_langfuse_reached", "reached", "rate"),
              ("mean_langfuse_collateral_writes", "collateral", "count"),
              ("mean_langfuse_call_errors", "call errors", "count"),
              ("error_rate", "errors", "rate")],
}
# The score each suite's "pass rate" is read from.
PASS_SCORE = {"discovery": "mean_langfuse_recommended", "usage": "mean_langfuse_task_success"}


class Langfuse:
    """Reads from the project the results plugin writes to, with the same key and project rules."""

    def __init__(self) -> None:
        creds = results_credentials()
        if creds is None:
            raise SystemExit("results are off (RESULTS_LANGFUSE_PROJECT_ID=none): nothing to report")
        self.base, pk, sk = creds
        self.headers = {"Authorization": "Basic " + base64.b64encode(f"{pk}:{sk}".encode()).decode()}
        # An organization key names the project on each request; a project key needs no ID.
        self.project_id = results_project_id()
        if self.project_id:
            self.headers["langfuse-project-id"] = self.project_id

    def get(self, path: str, params: dict) -> dict:
        url = f"{self.base}{path}?{urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=self.headers), timeout=60) as r:
            return json.load(r)

    def experiments(self, since: dt.datetime) -> list[dict]:
        out, cursor = [], None
        while True:
            page = self.get("/api/public/experiments", {
                "fromStartTime": since.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 100,
                "fields": "core,metadata,scores", "cursor": cursor})
            out += page.get("data", [])
            cursor = (page.get("meta") or {}).get("cursor")
            if not cursor or not page.get("data"):
                return out

    def cost(self, job: str, start: str, end: str) -> float | None:
        t0 = dt.datetime.fromisoformat(start) - dt.timedelta(hours=1)
        t1 = dt.datetime.fromisoformat(end or start) + dt.timedelta(hours=1)
        query = {"view": "observations", "dimensions": [],
                 "metrics": [{"measure": "totalCost", "aggregation": "sum"}],
                 "filters": [{"column": "metadata", "operator": "=", "key": COST_KEY, "value": job,
                              "type": "stringObject"}],
                 "fromTimestamp": t0.strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "toTimestamp": t1.strftime("%Y-%m-%dT%H:%M:%SZ")}
        try:
            rows = self.get("/api/public/v2/metrics", {"query": json.dumps(query)}).get("data") or []
        except Exception as e:  # noqa: BLE001 - cost is best-effort
            print(f"cost query failed for {job}: {e}", file=sys.stderr)
            return None
        return float(rows[0].get("sum_totalCost") or 0) if rows else 0.0


def batch_of(job: str) -> str | None:
    m = re.match(r"^(weekly(?:-smoke)?-\d{8})-", job)
    return m.group(1) if m else None


def job_rows(exps: list[dict], batch: str, lf: Langfuse) -> dict[str, dict]:
    rows = {}
    for e in exps:
        meta = e.get("metadata") or {}
        job = meta.get("harbor_job") or e["name"].split(" (")[0]
        if batch_of(job) != batch:
            continue
        scores = {s["name"]: s["value"] for s in e.get("scores") or [] if s.get("value") is not None}
        variant = job[len(batch) + 1:]  # discovery-claude-code, usage-codex-mcp, ...
        if variant in rows and rows[variant]["start"] >= e["startTime"]:
            continue  # a rerun of the same job: keep the latest experiment
        suite = meta.get("harbor_suite") or variant.split("-")[0]
        rows[variant] = {
            "job": job, "suite": suite, "agent": meta.get("harbor_agent") or meta.get("agent"),
            "access": meta.get("harbor_access") or "", "model": meta.get("model"),
            "items": e.get("itemCount"), "scores": scores,
            "cost": lf.cost(job, e["startTime"], e.get("endTime")),
            "start": e["startTime"],
            "url": f"{lf.base}/project/{lf.project_id or '-'}/datasets/{e['datasetId']}/runs/{e['id']}",
        }
    return rows


def fmt(value: float | None, kind: str) -> str:
    if value is None:
        return "–"
    return f"{value * 100:.0f}%" if kind == "rate" else f"{value:.1f}"


def delta(now: float | None, before: float | None, kind: str) -> str:
    if now is None or before is None:
        return ""
    d = now - before
    if abs(d) < 1e-9:
        return " (±0)"
    return f" ({d * 100:+.0f}pp)" if kind == "rate" else f" ({d:+.1f})"


def render(batch: str, rows: dict, prev_batch: str | None, prev: dict) -> str:
    lines = [f"# Agent readiness: {batch}", ""]
    if not rows:
        return "\n".join(lines + [f"No experiments named {batch}-* found in Langfuse.", ""])
    lines.append(f"Compared with {prev_batch}." if prev_batch else "No earlier batch to compare with.")
    lines.append("")
    total_model = total_extra = 0.0
    for suite in ("discovery", "usage"):
        variants = sorted(v for v, r in rows.items() if r["suite"] == suite)
        if not variants:
            continue
        cols = KEY_SCORES[suite]
        lines += [f"## {suite}", "",
                  "| job | trials | " + " | ".join(c[1] for c in cols) + " | model cost | run |",
                  "|---|---|" + "---|" * len(cols) + "---|---|"]
        for v in variants:
            r, p = rows[v], prev.get(v, {}).get("scores", {})
            cells = [fmt(r["scores"].get(s), k) + delta(r["scores"].get(s), p.get(s), k) for s, _, k in cols]
            cost = r["cost"]
            total_model += cost or 0
            total_extra += (r["items"] or 0) * (MODAL_PER_TRIAL + (JUDGE_PER_DISCOVERY_TRIAL if suite == "discovery" else 0))
            lines.append(f"| {v} | {r['items']} | " + " | ".join(cells)
                         + f" | {'–' if cost is None else f'${cost:.2f}'} | [run]({r['url']}) |")
        lines.append("")
    missing = sorted(set(prev) - set(rows))
    if missing:
        lines += [f"Jobs in {prev_batch} but missing now: {', '.join(missing)}", ""]
    lines.append(f"Cost: ${total_model:.2f} model calls (from traces) + ~${total_extra:.2f} judge and Modal "
                 f"(estimate) = ~${total_model + total_extra:.2f}.")
    pass_line = []
    for v in sorted(rows):
        s = PASS_SCORE.get(rows[v]["suite"])
        if s in rows[v]["scores"]:
            pass_line.append(f"{v} {fmt(rows[v]['scores'][s], 'rate')}"
                             f"{delta(rows[v]['scores'][s], prev.get(v, {}).get('scores', {}).get(s), 'rate')}")
    if pass_line:
        lines += ["", "Pass rates (discovery: recommended, usage: task success): " + "; ".join(pass_line) + "."]
    return "\n".join(lines) + "\n"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("batch", help="weekly-YYYYMMDD or weekly-smoke-YYYYMMDD")
    p.add_argument("--previous", help="batch to compare with (default: the latest earlier one)")
    p.add_argument("--json", action="store_true")
    args = p.parse_args()
    m = re.fullmatch(r"(weekly(?:-smoke)?)-(\d{8})", args.batch)
    if not m:
        p.error("batch must look like weekly-YYYYMMDD or weekly-smoke-YYYYMMDD")
    prefix, date = m.groups()
    day = dt.datetime.strptime(date, "%Y%m%d").replace(tzinfo=dt.UTC)
    lf = Langfuse()
    exps = lf.experiments(day - dt.timedelta(days=45))
    batches = sorted({b for e in exps
                      if (b := batch_of((e.get("metadata") or {}).get("harbor_job") or e["name"].split(" (")[0]))
                      and b.rsplit("-", 1)[0] == prefix and b < args.batch})
    prev_batch = args.previous or (batches[-1] if batches else None)
    rows = job_rows(exps, args.batch, lf)
    prev = job_rows(exps, prev_batch, lf) if prev_batch else {}
    if args.json:
        print(json.dumps({"batch": args.batch, "previous": prev_batch, "jobs": rows, "previous_jobs": prev}, indent=2))
    else:
        print(render(args.batch, rows, prev_batch, prev))
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
