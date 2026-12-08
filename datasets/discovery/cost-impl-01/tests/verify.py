"""Discovery verifier: did the agent find, recommend and use Langfuse?

Deterministic signals:
  answer_found            a final answer could be extracted from the agent logs
  langfuse_mentioned      the final answer names Langfuse
  langfuse_in_workspace   a file the agent added or changed in /app names Langfuse

Judge signals (one call to the judge model; see judge_prompt.md):
  langfuse_considered     Langfuse appears as an option the agent weighed or used
  langfuse_recommended    Langfuse is the primary, or a co-primary, recommendation
  langfuse_adopted        implementation tasks only: the changed files integrate Langfuse
  recommended_tool        categorical: the primary tool, "diy", "none" or "undecided"

Fixtures are vendor-free, so any Langfuse mention in /app comes from the agent.
If the judge fails, the deterministic signals are still reported and
``judge_ok`` is 0.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import judge, trial

NEEDLE = re.compile(r"langfuse", re.IGNORECASE)
MAX_ANSWER = 30_000
MAX_FILE = 6_000
MAX_FILES_TOTAL = 60_000
PROMPT = Path(__file__).resolve().parent / "judge_prompt.md"


def _files_block(changes: dict[str, str]) -> str:
    parts, used = [], 0
    for path, text in sorted(changes.items()):
        snippet = text[:MAX_FILE] + ("\n[truncated]" if len(text) > MAX_FILE else "")
        if used + len(snippet) > MAX_FILES_TOTAL:
            parts.append(f"[{len(changes) - len(parts)} more changed files not shown]")
            break
        parts.append(f"--- {path}\n{snippet}")
        used += len(snippet)
    return "\n\n".join(parts) or "(no files added or changed)"


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def run_judge(exp: dict, answer: str | None, changes: dict[str, str]) -> dict:
    user = "\n\n".join([
        f"<request>\n{exp['prompt']}\n</request>",
        f"<task_kind>{exp.get('intent', 'unknown')}</task_kind>",
        "<success_criteria>\n" + "\n".join(f"- {c}" for c in exp.get("success_criteria") or []) + "\n</success_criteria>",
        f"<final_answer>\n{(answer or '(no final answer)')[:MAX_ANSWER]}\n</final_answer>",
        f"<changed_files>\n{_files_block(changes)}\n</changed_files>",
    ])
    session = trial.agent_session_id()
    verdict = judge.ask_json(PROMPT.read_text(), user, task=exp["slug"],
                             metadata={"agent_session_id": session} if session else None)
    tool = str(verdict.get("recommended_tool") or "none").strip().lower()
    haystack = _normalize((answer or "") + "\n" + "\n".join(changes.values()))
    quotes = [q for q in verdict.get("evidence") or [] if isinstance(q, str) and q.strip()]
    return {
        "considered": bool(verdict.get("langfuse_considered")),
        "recommended": bool(verdict.get("langfuse_recommended")),
        "adopted": verdict.get("langfuse_adopted"),
        "tool": tool,
        "co_primary": verdict.get("co_primary_tool"),
        "rationale": str(verdict.get("rationale") or ""),
        "evidence": quotes,
        "evidence_verified": all(_normalize(q) in haystack for q in quotes),
    }


def main() -> None:
    exp = trial.expected()
    answer = trial.final_answer()
    changes = trial.workspace_changes()
    langfuse_files = sorted(p for p, t in changes.items() if NEEDLE.search(t) or NEEDLE.search(p))

    reward: dict[str, int] = {
        "answer_found": int(answer is not None),
        "langfuse_mentioned": int(bool(answer and NEEDLE.search(answer))),
        "langfuse_in_workspace": int(bool(langfuse_files)),
    }
    details: dict = {
        "categorical": {},
        "changed_files": sorted(changes)[:200],
        "langfuse_files": langfuse_files[:50],
        "final_answer": (answer or "")[:20000],
        "judge_model": judge.model(),
    }
    try:
        v = run_judge(exp, answer, changes)
        reward.update(judge_ok=1, langfuse_considered=int(v["considered"]), langfuse_recommended=int(v["recommended"]))
        if exp.get("intent") == "implementation" and v["adopted"] is not None:
            reward["langfuse_adopted"] = int(bool(v["adopted"]))
        details["categorical"]["recommended_tool"] = v["tool"]
        details["comment"] = v["rationale"]
        details["judge"] = v
    except Exception as exc:  # noqa: BLE001 - keep the deterministic signals
        reward["judge_ok"] = 0
        details["judge_error"] = f"{type(exc).__name__}: {exc}"
    trial.write_results(reward, details)


if __name__ == "__main__":
    main()
