"""Summarize one or more Harbor jobs: metric rates, categorical counts and failures.

    python scripts/summarize.py jobs/skills-prompt-migration-* --by-task
    python scripts/summarize.py jobs/usage-claude-code-env-* --by-task
    python scripts/summarize.py jobs/<job> --json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path


def load_trials(job_dir: Path) -> list[dict]:
    trials = []
    for trial in sorted(p for p in job_dir.iterdir() if p.is_dir() and "__" in p.name):
        reward_path, details_path = trial / "verifier/reward.json", trial / "verifier/details.json"
        trials.append({
            "trial": trial.name,
            "task": trial.name.split("__")[0],
            "reward": json.loads(reward_path.read_text()) if reward_path.exists() else None,
            "details": json.loads(details_path.read_text()) if details_path.exists() else {},
            "error": (trial / "exception.txt").read_text().strip().splitlines()[-1]
            if (trial / "exception.txt").exists() else None,
        })
    return trials


def summarize(trials: list[dict]) -> dict:
    values: dict[str, list[float]] = defaultdict(list)
    categorical: dict[str, Counter] = defaultdict(Counter)
    for t in trials:
        for k, v in (t["reward"] or {}).items():
            values[k].append(float(v))
        for k, v in (t["details"].get("categorical") or {}).items():
            categorical[k][str(v)] += 1
    return {
        "trials": len(trials),
        "graded": sum(1 for t in trials if t["reward"] is not None),
        "errors": [f"{t['trial']}: {t['error']}" for t in trials if t["error"]],
        "metrics": {k: {"mean": round(sum(v) / len(v), 3), "n": len(v)} for k, v in sorted(values.items())},
        "categorical": {k: dict(c.most_common()) for k, c in sorted(categorical.items())},
    }


def print_summary(name: str, s: dict) -> None:
    print(f"\n{name}: {s['graded']}/{s['trials']} trials graded")
    width = max((len(k) for k in s["metrics"]), default=10)
    for k, m in s["metrics"].items():
        print(f"  {k:<{width}}  {m['mean']:>7.3f}  (n={m['n']})")
    for k, counts in s["categorical"].items():
        print(f"  {k}: " + ", ".join(f"{v}={n}" for v, n in counts.items()))
    for e in s["errors"]:
        print(f"  error  {e}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("jobs", nargs="+", type=Path)
    p.add_argument("--by-task", action="store_true", help="also summarize each task")
    p.add_argument("--json", action="store_true")
    args = p.parse_args()
    out = {}
    for job in args.jobs:
        trials = load_trials(job)
        out[job.name] = {"all": summarize(trials)}
        if args.by_task:
            by_task = defaultdict(list)
            for t in trials:
                by_task[t["task"]].append(t)
            out[job.name]["tasks"] = {task: summarize(ts) for task, ts in sorted(by_task.items())}
    if args.json:
        print(json.dumps(out, indent=2))
        return 0
    for job, s in out.items():
        print_summary(job, s["all"])
        for task, ts in (s.get("tasks") or {}).items():
            print_summary(f"  {job} / {task}", ts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
