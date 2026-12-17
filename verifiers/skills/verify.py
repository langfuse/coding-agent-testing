"""Skills verifier: did the agent use the skill as intended, and did it do the task?

Metrics:

  answer_found            a final answer could be extracted from the agent logs
  answer_contains_v2      share of ``expected_output.contains`` substrings in the answer
                          (only when the item has ``contains``)
  reference_file_invoked  the agent read the reference file the item expects; an empty
                          expected file means it should read none besides SKILL.md
                          (only when the item has ``invoked_reference_file``)
  skill_used              the agent loaded an installed skill (Skill tool or SKILL.md read)
  task_completed          judge: the answer and changed files meet the item's expectations
  used_correctly          judge: the expected tool is used the expected way
                          (only when the item has ``tool``)

Skill reads are taken from the agent's tool-call inputs: any path of the form
``skills/<skill>/<file>``, plus the Skill tool. The judge sees the item's
``expected_output`` (substrings, reference answer, rubric, notes) except
``invoked_reference_file``; without other expectations it judges the request itself.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import judge, trial

USAGE = Path(os.environ.get("CHECK_USAGE", "/harness/out/usage.json"))

SKILL_FILE = re.compile(r"skills/(?P<skill>[A-Za-z0-9][A-Za-z0-9_.-]*)/(?P<file>[A-Za-z0-9_./-]+\.md)\b")
MAX_ANSWER = 30_000
MAX_FILE = 6_000
MAX_FILES_TOTAL = 60_000
MAX_EXPECTED = 15_000
PROMPT = Path(__file__).resolve().parent / "judge_prompt.md"


def skill_reads(calls: list[tuple[str, str]]) -> list[dict]:
    """Skill files the agent opened, in order, without duplicates."""
    reads, seen = [], set()
    for name, text in calls:
        found = []
        if name == "Skill":
            try:
                skill = json.loads(text).get("skill") or json.loads(text).get("name")
            except (ValueError, AttributeError):
                skill = None
            if skill:
                found.append((str(skill), "SKILL.md"))
        found += [(m.group("skill"), m.group("file")) for m in SKILL_FILE.finditer(text)]
        for skill, file in found:
            if (skill, file) not in seen:
                seen.add((skill, file))
                reads.append({"skill": skill, "file": file, "tool": name})
    return reads


def reference_file_score(expected_file: str, reads: list[dict]) -> tuple[int, str]:
    references = [r["file"] for r in reads if r["file"].rsplit("/", 1)[-1] != "SKILL.md"]
    read_list = ", ".join(references) or "none"
    if not expected_file:
        return (0 if references else 1), f"expected no reference file; read: {read_list}"
    wanted = expected_file.rsplit("/", 1)[-1]
    hit = any(f.rsplit("/", 1)[-1] == wanted for f in references)
    return int(hit), f"expected {wanted}; read: {read_list}"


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


def run_judge(exp: dict, answer: str | None, changes: dict[str, str]) -> dict:
    # Reference-file reads are scored from the tool calls; the judge can't see them.
    expectations = {k: v for k, v in (exp.get("expected_output") or {}).items() if k != "invoked_reference_file"}
    expected_output = (json.dumps(expectations, indent=1, ensure_ascii=False)[:MAX_EXPECTED] if expectations
                       else "(none given: judge whether the result does what the request asks)")
    user = "\n\n".join([
        f"<request>\n{exp['prompt']}\n</request>",
        f"<expectations>\n{expected_output}\n</expectations>",
        f"<final_answer>\n{(answer or '(no final answer)')[:MAX_ANSWER]}\n</final_answer>",
        f"<changed_files>\n{_files_block(changes)}\n</changed_files>",
    ])
    session = trial.agent_session_id()
    verdict = judge.ask_json(PROMPT.read_text(), user, task=exp["slug"],
                             metadata={"agent_session_id": session} if session else None)
    return {
        "task_completed": bool(verdict.get("task_completed")),
        "used_correctly": verdict.get("used_correctly"),
        "criteria": verdict.get("criteria") or [],
        "rationale": str(verdict.get("rationale") or ""),
    }


def main() -> None:
    exp = trial.expected()
    eo = exp.get("expected_output") or {}
    answer = trial.final_answer()
    changes = trial.workspace_changes()
    reads = skill_reads(trial.tool_calls())

    reward: dict[str, float | int] = {
        "answer_found": int(answer is not None),
        "skill_used": int(any(r["file"].rsplit("/", 1)[-1] == "SKILL.md" for r in reads)),
    }
    details: dict = {"categorical": {}, "skill_files_read": reads, "changed_files": sorted(changes)[:200],
                     "final_answer": (answer or "")[:20000], "judge_model": judge.model()}
    comments = []

    contains = eo.get("contains") or []
    if contains:
        text = (answer or "").lower()
        missing = [c for c in contains if c.lower() not in text]
        reward["answer_contains_v2"] = round((len(contains) - len(missing)) / len(contains), 4)
        details["missing_substrings"] = missing
    if "invoked_reference_file" in eo:
        reward["reference_file_invoked"], note = reference_file_score(eo["invoked_reference_file"] or "", reads)
        comments.append(note)
    if USAGE.exists():
        try:
            details["harness"] = json.loads(USAGE.read_text())
        except (OSError, ValueError) as exc:
            details["harness_error"] = f"{type(exc).__name__}: {exc}"

    if os.environ.get("SKIP_JUDGE") == "1" or exp.get("skip_judge"):
        details["judge_skipped"] = True
    else:
        try:
            v = run_judge(exp, answer, changes)
            reward["judge_ok"] = 1
            reward["task_completed"] = int(v["task_completed"])
            if eo.get("tool") and v["used_correctly"] is not None:
                reward["used_correctly"] = int(bool(v["used_correctly"]))
            details["judge"] = v
            comments.insert(0, v["rationale"])
        except Exception as exc:  # noqa: BLE001 - keep the deterministic signals
            reward["judge_ok"] = 0
            details["judge_error"] = f"{type(exc).__name__}: {exc}"
    details["comment"] = " | ".join(c for c in comments if c)
    trial.write_results(reward, details)


if __name__ == "__main__":
    main()
