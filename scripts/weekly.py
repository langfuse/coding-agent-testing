"""Run the weekly batch: discovery and usage (env, mcp, skill) for each agent, then report.

    python scripts/weekly.py                 # full batch, ~1.5-2 h, ~$40
    python scripts/weekly.py --smoke         # one task per job, to check the setup (~15 min)
    python scripts/weekly.py --dry-run       # print the jobs only

Each agent gets its own lane, and the lanes run side by side. A lane runs its jobs one after
another: discovery (-n 4), then usage with --access env, mcp and skill (-n 2 each, so at most
4 usage trials run at once across both lanes). Jobs are named
weekly-<YYYYMMDD>-<dataset>-<agent>[-<access>] (weekly-smoke-... with --smoke), so
scripts/weekly_report.py can find this batch and the previous one in Langfuse.

Logs go to build/weekly/<batch>/<job>.log. At the end it runs scripts/weekly_report.py for
the batch and writes the Markdown summary to build/weekly/<batch>/summary.md.
"""

from __future__ import annotations

import argparse
import datetime as dt
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ("claude-code", "codex")
ACCESS_MODES = ("env", "mcp", "skill")
# One task per job for --smoke: cheap, fast, and each touches the parts a full run needs.
SMOKE_TASKS = {"discovery": ["cost-impl-01"], "usage": ["orient-project-overview"]}


def jobs_for(agent: str, batch: str, smoke: bool) -> list[tuple[str, list[str]]]:
    jobs = [(f"{batch}-discovery-{agent}", ["discovery", "-n", "4"])]
    jobs += [(f"{batch}-usage-{agent}-{a}", ["usage", "--access", a, "-n", "2"]) for a in ACCESS_MODES]
    out = []
    for name, args in jobs:
        args = [*args, "--agent", agent, "--job-name", name]
        if smoke:
            args += ["--tasks", *SMOKE_TASKS[args[0]]]
        out.append((name, args))
    return out


def run_lane(jobs: list[tuple[str, list[str]]], log_dir: Path, results: dict, dry_run: bool) -> None:
    for name, args in jobs:
        cmd = [sys.executable, str(ROOT / "scripts/run_suite.py"), *args]
        if dry_run:
            print(" ".join(cmd[1:]), flush=True)
            results[name] = 0
            continue
        start = time.monotonic()
        print(f"start {name}", flush=True)
        with (log_dir / f"{name}.log").open("w") as log:
            rc = subprocess.call(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        results[name] = rc
        print(f"done  {name}: exit {rc} after {(time.monotonic() - start) / 60:.0f} min", flush=True)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--date", help="batch date YYYYMMDD (default: today, UTC)")
    p.add_argument("--agents", nargs="+", choices=AGENTS, default=list(AGENTS))
    p.add_argument("--smoke", action="store_true", help="one task per job, batch prefix weekly-smoke")
    p.add_argument("--dry-run", action="store_true", help="print the jobs only")
    p.add_argument("--no-report", action="store_true", help="skip scripts/weekly_report.py at the end")
    args = p.parse_args()

    date = args.date or dt.datetime.now(dt.UTC).strftime("%Y%m%d")
    prefix = "weekly-smoke" if args.smoke else "weekly"
    batch = f"{prefix}-{date}"
    log_dir = ROOT / "build/weekly" / batch
    log_dir.mkdir(parents=True, exist_ok=True)
    print(f"batch {batch}: logs in {log_dir.relative_to(ROOT)}", flush=True)

    results: dict[str, int] = {}
    lanes = [threading.Thread(target=run_lane, args=(jobs_for(a, batch, args.smoke), log_dir, results, args.dry_run))
             for a in args.agents]
    for i, t in enumerate(lanes):
        t.start()
        if i == 0 and not args.dry_run:
            time.sleep(20)  # stagger the lanes so their first Modal sandboxes don't start in the same second
    for t in lanes:
        t.join()

    failed = sorted(name for name, rc in results.items() if rc != 0)
    print(f"\n{len(results) - len(failed)}/{len(results)} jobs exited 0" + (f"; failed: {', '.join(failed)}" if failed else ""))
    if args.dry_run or args.no_report:
        return 1 if failed else 0
    # Experiment-level scores are written at job end; give Langfuse a moment before reading them.
    time.sleep(60)
    report = subprocess.run([sys.executable, str(ROOT / "scripts/weekly_report.py"), batch],
                            cwd=ROOT, capture_output=True, text=True, check=False)
    (log_dir / "summary.md").write_text(report.stdout)
    print(report.stdout)
    if report.returncode:
        print(report.stderr, file=sys.stderr)
    return 1 if failed or report.returncode else 0


if __name__ == "__main__":
    sys.exit(main())
