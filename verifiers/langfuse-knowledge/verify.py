"""langfuse-knowledge verifier: does the answer agree with the reference answer?

The agent's final answer is graded by the judge model (one call; see judge_prompt.md)
against the item's reference answer, the facts it must mention and the statements it
must not make.

Metrics:
  answer_found            a final answer was extracted from the agent logs
  correct                 the judge's verdict is "correct"
  answer_score            1 correct, 0.5 partially correct, 0 incorrect
  must_mention_coverage   share of the must-mention facts the answer covers
  must_not_say_violations must-not-say statements the answer makes
  contradiction           the answer makes a must-not-say statement or otherwise contradicts the reference
  abstained               the answer does not answer (does not know, only points elsewhere)
  judge_ok                the judge returned a usable verdict
  verdict                 categorical: correct, partially_correct, incorrect, no_answer

Without a final answer the judge is not called: the trial is incorrect with verdict
no_answer. If the judge fails, ``judge_ok`` is 0 and the graded metrics are left out.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import judge, trial

MAX_ANSWER = 30_000
PROMPT = Path(__file__).resolve().parent / "judge_prompt.md"
SCORES = {"correct": 1.0, "partially_correct": 0.5, "incorrect": 0.0}


def _bullets(values: list[str]) -> str:
    return "\n".join(f"- {v}" for v in values) or "(none)"


def judge_input(exp: dict, answer: str) -> str:
    out = exp["expected_output"]
    return "\n\n".join([
        f"<question>\n{exp['prompt']}\n</question>",
        f"<reference_answer>\n{out['reference_answer']}\n</reference_answer>",
        f"<must_mention>\n{_bullets(out.get('must_mention') or [])}\n</must_mention>",
        f"<must_not_say>\n{_bullets(out.get('must_not_say') or [])}\n</must_not_say>",
        f"<answer>\n{answer[:MAX_ANSWER]}\n</answer>",
    ])


def grade(exp: dict, verdict: dict) -> tuple[dict, dict]:
    """(numeric metrics, details) from the judge's verdict; raises ValueError on an unusable one."""
    label = str(verdict.get("verdict") or "").strip().lower()
    if label not in SCORES:
        raise ValueError(f"unknown verdict {label!r}")
    out = exp["expected_output"]
    facts = [f for f in verdict.get("must_mention") or [] if isinstance(f, dict)]
    banned = [s for s in verdict.get("must_not_say") or [] if isinstance(s, dict)]
    n_facts = len(out.get("must_mention") or [])
    covered = sum(bool(f.get("covered")) for f in facts[:n_facts])
    violations = sum(bool(s.get("violated")) for s in banned[:len(out.get("must_not_say") or [])])
    reward = {
        "correct": int(label == "correct"),
        "answer_score": SCORES[label],
        "must_mention_coverage": round(covered / n_facts, 3) if n_facts else 1.0,
        "must_not_say_violations": violations,
        "contradiction": int(violations > 0 or bool(verdict.get("contradicts_reference"))),
        "abstained": int(bool(verdict.get("abstained"))),
    }
    details = {"verdict": label, "rationale": str(verdict.get("rationale") or ""),
               "must_mention": facts, "must_not_say": banned}
    return reward, details


def main() -> None:
    exp = trial.expected()
    answer = (trial.final_answer() or "").strip()
    reward: dict = {"answer_found": int(bool(answer))}
    details: dict = {"slug": exp["slug"], "question": exp["prompt"], "answer": answer[:MAX_ANSWER],
                     "judge_model": judge.model()}
    if not answer:
        reward.update(correct=0, answer_score=0.0, must_mention_coverage=0.0, must_not_say_violations=0,
                      contradiction=0, abstained=1, judge_ok=1)
        details.update(categorical={"verdict": "no_answer"}, comment="No final answer in the agent logs.")
        trial.write_results(reward, details)
        return
    try:
        verdict = judge.ask_json(PROMPT.read_text(), judge_input(exp, answer), task=exp["slug"])
        graded, judged = grade(exp, verdict)
    except (RuntimeError, ValueError) as error:
        reward["judge_ok"] = 0
        details.update(judge_error=str(error), comment=f"Judge failed: {error}")
        trial.write_results(reward, details)
        return
    reward.update(graded, judge_ok=1)
    details.update(judged, categorical={"verdict": judged["verdict"]},
                   comment=f"{judged['verdict']}: {judged['rationale']}")
    trial.write_results(reward, details)


if __name__ == "__main__":
    main()
