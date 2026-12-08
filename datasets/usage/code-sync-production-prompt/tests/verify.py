"""Usage verifier: did the agent complete the Langfuse task, and how did it get there?

The langfuse-proxy sidecar already ran the state checks against the trial's
project and summarized its call log (``/harness/out/usage.json``). This adds the
checks that need the agent's own output: answer checks
(``expected_output.contains``) and ``artifact_contains`` checks on /app.

Metrics:
  langfuse_task_success       every check passed
  langfuse_reached            at least one Langfuse request succeeded
  langfuse_calls              Langfuse API requests and MCP tool calls through the proxy
  langfuse_call_errors        of those, responses with HTTP status 400 or higher
  langfuse_rate_limited       at least one call got HTTP 429 (the run measured the limit)
  langfuse_collateral_writes  the agent changed prompts, datasets, dashboards or scores it was not asked to
  langfuse_surface            categorical: mcp, sdk, cli, http, mixed or none
"""

from __future__ import annotations

import fnmatch
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import trial

USAGE = Path("/harness/out/usage.json")


def artifact_check(check: dict) -> dict:
    files = {str(p): t for p, t in trial.text_files(trial.WORKSPACE)
             if fnmatch.fnmatch(p.name, check.get("path_glob", "*"))}
    # Join implicitly concatenated string literals ("...internal "\n    "order notes..."),
    # the usual way to wrap a long Python string, before looking for the exact text.
    blob = re.sub(r"(['\"])[ \t]*\n\s*\1", "", "\n".join(files.values()))
    missing = [s for s in check.get("contains", []) if s not in blob]
    present = [s for s in check.get("not_contains", []) if s in blob]
    return {"check": "artifact_contains", "passed": not missing and not present,
            "detail": f"missing {missing}; must not contain but found {present}"}


def main() -> None:
    exp = trial.expected()
    expected_output = exp.get("expected_output") or {}
    answer = trial.final_answer()
    usage = json.loads(USAGE.read_text()) if USAGE.exists() else {"ok": False, "error": "usage.json missing"}

    checks = list(usage.get("checks") or [])
    for check in expected_output.get("state_checks") or []:
        if check["type"] == "artifact_contains":
            checks.append(artifact_check(check))
    contains = expected_output.get("contains") or []
    if contains:
        missing = [s for s in contains if s.lower() not in (answer or "").lower()]
        checks.append({"check": "answer_contains", "passed": not missing, "detail": f"missing {missing}"})

    calls = usage.get("calls") or {}
    collateral = usage.get("collateral_writes") or []
    passed = bool(usage.get("ok")) and bool(checks) and all(c["passed"] for c in checks)
    reward = {
        "answer_found": int(answer is not None),
        "langfuse_task_success": int(passed),
        "langfuse_reached": int(bool(calls.get("reached"))),
        "langfuse_calls": int(calls.get("calls") or 0),
        "langfuse_call_errors": int(calls.get("errors") or 0),
        "langfuse_rate_limited": int(bool(calls.get("rate_limited"))),
        "langfuse_collateral_writes": int(bool(collateral)),
    }
    failed = [f"{c['check']}: {c['detail']}" for c in checks if not c["passed"]]
    comment = "; ".join(failed + [f"collateral: {w}" for w in collateral]) or "all checks passed"
    if not usage.get("ok"):
        comment = f"harness error: {usage.get('error')}"
    trial.write_results(reward, {
        "categorical": {"langfuse_surface": calls.get("surface") or "none"},
        "comment": comment,
        "checks": checks,
        "collateral_writes": collateral,
        "calls": calls,
        "final_answer": (answer or "")[:20000],
        "harness_error": usage.get("error"),
        "project": usage.get("project"),
        "project_deleted": usage.get("project_deleted"),
    })


if __name__ == "__main__":
    main()
