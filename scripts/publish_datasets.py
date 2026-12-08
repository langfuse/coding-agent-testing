"""Publish the suites to Harbor Hub as private, versioned datasets.

    harbor auth login                                  # once (or set HARBOR_API_KEY)
    python scripts/publish_datasets.py --org <harbor-org>
    python scripts/publish_datasets.py --org <harbor-org> --share <other-org> usage
    python scripts/publish_datasets.py --org <harbor-org> --dry-run   # build manifests only

One Harbor dataset per suite, and one per skills set:

    <org>/agent-testing-discovery
    <org>/agent-testing-usage
    <org>/agent-testing-skills-<set>

Each is built into build/hub/<dataset>/ with a dataset.toml that pins every task by
content hash, then published with `harbor publish --private`, tagged with the
catalog revision (e.g. agent-testing-usage-v1). Republishing unchanged tasks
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

HUB_DIR = ROOT / "build/hub"


def datasets(suites: list[str]) -> list[tuple[str, str | None]]:
    return [(suite, s) for suite in suites for s in build_tasks.sets(suite)]


def dataset_name(suite: str, set_name: str | None) -> str:
    return f"agent-testing-{suite}" + (f"-{set_name}" if set_name else "")


def harbor(*args: str, cwd: Path) -> None:
    cmd = ["harbor", *args]
    print("  $ " + " ".join(cmd))
    subprocess.run(cmd, cwd=cwd, check=True, env={**os.environ, "HARBOR_TELEMETRY": "off"},
                   stdin=subprocess.DEVNULL)


def build_dataset(org: str, suite: str, set_name: str | None) -> tuple[Path, str]:
    name = dataset_name(suite, set_name)
    target = HUB_DIR / name
    shutil.rmtree(target, ignore_errors=True)
    catalog = build_tasks.load_catalog(suite, set_name)
    target.mkdir(parents=True)
    for item in sorted(catalog["items"], key=lambda i: i["metadata"]["slug"]):
        build_tasks.build_task(suite, item, catalog["catalog_revision"], target, org)
    harbor("datasets", "init", f"{org}/{name}", "-o", ".", "--description", catalog["description"][:500],
           cwd=target)
    harbor("datasets", "add", ".", "--scan", cwd=target)
    return target, catalog["catalog_revision"]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("suites", nargs="*", default=list(build_tasks.SUITES), help="default: all suites")
    p.add_argument("--org", required=True, help="your Harbor organization (task and dataset names start with it)")
    p.add_argument("--share", action="append", default=[], help="also share with this Harbor organization")
    p.add_argument("--dry-run", action="store_true", help="build the datasets and manifests, don't publish")
    args = p.parse_args()
    unknown = set(args.suites) - set(build_tasks.SUITES)
    if unknown:
        p.error(f"unknown suite(s): {sorted(unknown)}")

    published = []
    for suite, set_name in datasets(args.suites):
        print(f"{args.org}/{dataset_name(suite, set_name)}")
        target, revision = build_dataset(args.org, suite, set_name)
        if args.dry_run:
            continue
        share = [x for org in args.share for x in ("--share", org)]
        harbor("publish", ".", "--private", "-t", revision, *share, *(["-y"] if share else []), cwd=target)
        published.append(f"{args.org}/{dataset_name(suite, set_name)}")
    if published:
        print(json.dumps({"published": published}, indent=1))
        print("Browse them at https://hub.harborframework.com/datasets")
    return 0


if __name__ == "__main__":
    sys.exit(main())
