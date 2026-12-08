"""Publish the suites to Harbor Hub as private, versioned datasets.

    harbor auth login                                  # once (or set HARBOR_API_KEY)
    python scripts/publish_datasets.py --org <harbor-org>
    python scripts/publish_datasets.py --org <harbor-org> --share <other-org> usage
    python scripts/publish_datasets.py --org <harbor-org> --dry-run   # stage and write manifests only

One Harbor dataset per suite, and one per skills set:

    <org>/agent-testing-discovery
    <org>/agent-testing-usage
    <org>/agent-testing-skills-<set>

Each is staged in build/hub/<dataset>/ (discovery and usage: a copy of the committed
tasks in datasets/; skills: built from the set's catalog) with a dataset.toml that pins every task by
content hash, then published with `harbor publish --private`, tagged with the
revision from its dataset.json (e.g. agent-testing-usage-v1). Republishing unchanged tasks
is a no-op; a changed task gets a new hash and the dataset a new version.

Published task archives contain the whole task folder: prompt, fixture, sidecar
code and verifier (with expected answers and judge prompts). No keys: those come
from environment variables when a trial runs.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_tasks
import run_suite

HUB_DIR = ROOT / "build/hub"
# Task names in datasets/ start with this placeholder; publishing needs your Harbor organization there.
PLACEHOLDER_ORG = "agent-testing"
IGNORE = shutil.ignore_patterns("node_modules", ".venv", "__pycache__", ".DS_Store", ".pytest_cache")


def datasets(suites: list[str]) -> list[tuple[str, str | None]]:
    """(suite, set) per Harbor dataset: one per committed suite, one per set of a built suite."""
    return [(suite, s) for suite in suites
            for s in (build_tasks.sets(suite) if suite in run_suite.BUILT else [None])]


def harbor(*args: str, cwd: Path) -> None:
    cmd = ["harbor", *args]
    print("  $ " + " ".join(cmd))
    subprocess.run(cmd, cwd=cwd, check=True, env={**os.environ, "HARBOR_TELEMETRY": "off"},
                   stdin=subprocess.DEVNULL)


def stage_dataset(org: str, suite: str, set_name: str | None) -> tuple[Path, dict]:
    """Put the dataset's tasks in build/hub/<name> with <org> in the task names, and write its manifest."""
    if suite in run_suite.BUILT:  # built from the set's catalog
        catalog = build_tasks.load_catalog(suite, set_name)
        info = {"name": f"agent-testing-{suite}" + (f"-{set_name}" if set_name else ""),
                "description": catalog["description"], "catalog_revision": catalog["catalog_revision"]}
    else:
        info = json.loads((run_suite.DATASETS / suite / "dataset.json").read_text())
    target = HUB_DIR / info["name"]
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    if suite in run_suite.BUILT:
        for item in sorted(catalog["items"], key=lambda i: i["metadata"]["slug"]):
            build_tasks.build_task(suite, item, catalog["catalog_revision"], target, org)
    for task in run_suite.task_dirs(suite) if suite in run_suite.COMMITTED else []:
        shutil.copytree(task, target / task.name, ignore=IGNORE)
        toml = target / task.name / "task.toml"
        text = toml.read_text()
        name = f'name = "{PLACEHOLDER_ORG}/{suite}-{task.name}"'
        if text.count(name) != 1:
            raise ValueError(f"{toml}: expected one line {name}")
        toml.write_text(text.replace(name, f'name = "{org}/{suite}-{task.name}"'))
    harbor("datasets", "init", f"{org}/{info['name']}", "-o", ".", "--description", info["description"][:500],
           cwd=target)
    harbor("datasets", "add", ".", "--scan", cwd=target)
    return target, info


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("suites", nargs="*", default=list(run_suite.SUITES), help="default: all suites")
    p.add_argument("--org", required=True, help="your Harbor organization (task and dataset names start with it)")
    p.add_argument("--share", action="append", default=[], help="also share with this Harbor organization")
    p.add_argument("--dry-run", action="store_true", help="stage the datasets and manifests, don't publish")
    args = p.parse_args()
    unknown = set(args.suites) - set(run_suite.SUITES)
    if unknown:
        p.error(f"unknown suite(s): {sorted(unknown)}")

    published = []
    for suite, set_name in datasets(args.suites):
        target, info = stage_dataset(args.org, suite, set_name)
        print(f"{args.org}/{info['name']}")
        if args.dry_run:
            continue
        share = [x for org in args.share for x in ("--share", org)]
        harbor("publish", ".", "--private", "-t", info["catalog_revision"], *share, *(["-y"] if share else []),
               cwd=target)
        published.append(f"{args.org}/{info['name']}")
    if published:
        print(json.dumps({"published": published}, indent=1))
        print("Browse them at https://hub.harborframework.com/datasets")
    return 0


if __name__ == "__main__":
    sys.exit(main())
