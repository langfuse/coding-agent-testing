"""Build the Harbor tasks of the skills and langfuse-knowledge datasets from their catalogs.

    python scripts/build_tasks.py           # -> build/tasks/skills/<set>/, build/tasks/langfuse-knowledge/

The discovery and usage datasets are not built: their tasks are committed under
datasets/. Skills has one catalog per set (datasets/skills/<set>/catalog.json ->
build/tasks/skills/<set>/); langfuse-knowledge has one catalog
(datasets/langfuse-knowledge/catalog.json -> build/tasks/langfuse-knowledge/).

One task per catalog item:

    build/tasks/<suite>/<slug>/
      task.toml             metadata, artifacts, verifier and environment settings
      instruction.md        the item's prompt, verbatim
      environment/
        Dockerfile          neutral base image; copies the fixture to /app
        app/                copy of fixtures/workspaces/<fixture>
        docker-compose.yaml model-proxy + langfuse sidecar
        model-proxy/        sidecars/model-proxy
        langfuse-proxy/     sidecars/langfuse-proxy + seed fixture + the item's checks
      tests/                verifier image: never enters the agent's container
        Dockerfile, test.sh, verify.py, common/, expected.json, fixture_manifest.json

Generated tasks are not committed. Rebuild after changing a catalog under datasets/,
fixtures/, sidecars/ or verifiers/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITES = ("skills", "langfuse-knowledge")
# Suites whose tasks get a fresh Langfuse project through the langfuse sidecar,
# and the fixture it is seeded with ("none": an empty project).
LANGFUSE_SEED = {"skills": "none"}
# Suites whose verifier calls the judge model.
JUDGED = {"skills", "langfuse-knowledge"}
OUT = ROOT / "build/tasks"
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")
FIXTURE_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
DEFAULT_FIXTURE = "empty-v1"
AGENT_TIMEOUT_S = 1800
# Harbor task names are <org>/<name>; publishing needs <org> to be your Harbor organization.
DEFAULT_ORG = "agent-testing"
IGNORE = shutil.ignore_patterns("node_modules", ".venv", "__pycache__", ".DS_Store", ".pytest_cache")
EXCLUDE = '["node_modules", ".venv", ".git", "__pycache__", ".next"]'

DOCKERFILE = """\
# Neutral workspace: no vendor tooling or credentials. Harbor installs the agent CLI.
FROM node:22-bookworm
RUN apt-get update \\
 && apt-get install -y --no-install-recommends python3-pip python3-venv \\
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY app/ /app/
"""

VERIFIER_DOCKERFILE = """\
FROM python:3.12-slim
COPY . /tests/
RUN chmod +x /tests/test.sh
"""

TEST_SH = """\
#!/bin/sh
# Runs in its own container after the agent's container has stopped.
mkdir -p /logs/verifier
python3 /tests/verify.py || echo '{"verifier_error": 1}' > /logs/verifier/reward.json
"""

# Harbor's Modal (DinD) backend forwards only host vars referenced as ${VAR} or
# ${VAR:-default}; a ${VAR:?msg} reference is never sent, so required keys use :-
# and the sidecars refuse to start without them.
MODEL_PROXY = """\
  model-proxy:
    build:
      context: ./model-proxy
    expose:
      - "8080"
    environment:
      ANTHROPIC_URL: ${{MODEL_PROXY_ANTHROPIC_URL:-https://api.anthropic.com}}
      ANTHROPIC_KEY: ${{MODEL_PROXY_ANTHROPIC_KEY:-${{LANGFUSE_GATEWAY_KEY:-}}}}
      OPENAI_URL: ${{MODEL_PROXY_OPENAI_URL:-https://api.openai.com}}
      OPENAI_KEY: ${{MODEL_PROXY_OPENAI_KEY:-${{LANGFUSE_GATEWAY_KEY:-}}}}
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)"]
      interval: 2s
      timeout: 5s
      retries: 15
      start_period: 3s
"""

# The org key reaches this sidecar either from the host environment or, on Modal,
# from a Modal secret mounted into the sandbox (scripts/run_suite.py sets that up).
LANGFUSE_PROXY = """\
  langfuse:
    build:
      context: ./langfuse-proxy
    expose:
      - "3000"
    environment:
      LANGFUSE_ORG_PUBLIC_KEY: ${LANGFUSE_ORG_PUBLIC_KEY:-${LANGFUSE_PUBLIC_KEY:-}}
      LANGFUSE_ORG_SECRET_KEY: ${LANGFUSE_ORG_SECRET_KEY:-${LANGFUSE_SECRET_KEY:-}}
      LANGFUSE_ORG_BASE_URL: ${LANGFUSE_ORG_BASE_URL:-${LANGFUSE_BASE_URL:-https://cloud.langfuse.com}}
      LANGFUSE_GATEWAY_KEY: ${LANGFUSE_GATEWAY_KEY:-${MODEL_PROXY_OPENAI_KEY:-}}
      LANGFUSE_GATEWAY_HOST: ${LANGFUSE_GATEWAY_HOST:-}
      MODEL_PROXY_OPENAI_URL: ${MODEL_PROXY_OPENAI_URL:-}
      MODEL_PROXY_ANTHROPIC_URL: ${MODEL_PROXY_ANTHROPIC_URL:-}
      TRIAL_ID: ${COMPOSE_PROJECT_NAME}
      SEED_FIXTURE: __SEED__
    healthcheck:
      # Ready once the trial's project is created and seeded (usually 1-3 minutes).
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:3000/healthz', timeout=4)"]
      interval: 5s
      timeout: 5s
      retries: 120
      start_period: 10s
"""


def toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    raise TypeError(f"unsupported TOML value: {value!r}")


def sets(suite: str) -> list[str | None]:
    """The suite's sets: [None] for a single-catalog suite, else the set names."""
    root = ROOT / "datasets" / suite
    if (root / "catalog.json").exists():
        return [None]
    return sorted(p.parent.name for p in root.glob("*/catalog.json"))


def load_catalog(suite: str, set_name: str | None = None) -> dict:
    path = ROOT / "datasets" / suite / (f"{set_name}/catalog.json" if set_name else "catalog.json")
    catalog = json.loads(path.read_text())
    slugs = [i["metadata"]["slug"] for i in catalog["items"]]
    if len(set(slugs)) != len(slugs):
        raise ValueError(f"{path}: duplicate slugs")
    return catalog


def fixture_dir(item: dict) -> Path:
    name = item["metadata"].get("fixture") or DEFAULT_FIXTURE
    if not all(FIXTURE_PART.match(part) for part in name.split("/")):
        raise ValueError(f"invalid fixture {name!r}")
    path = ROOT / "fixtures/workspaces" / name
    if not path.is_dir():
        raise FileNotFoundError(path)
    return path


def manifest(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def task_toml(suite: str, item: dict, revision: str, org: str = DEFAULT_ORG) -> str:
    meta = item["metadata"]
    scalar_meta = {
        "suite": suite,
        "catalog_revision": revision,
        "item_id": item["id"],
        **{k: v for k, v in meta.items() if isinstance(v, (str, int, float, bool)) and k != "catalog_revision"},
    }
    artifacts = [
        f'{{ source = "/app", destination = "workspace", exclude = {EXCLUDE} }}',
        '{ source = "/logs/agent", destination = "agent" }',
    ]
    if suite in LANGFUSE_SEED:
        artifacts.append('{ source = "/harness/out", service = "langfuse", destination = "harness" }')
    lines = [
        'schema_version = "1.4"',
        "artifacts = [\n  " + ",\n  ".join(artifacts) + ",\n]",
        "",
        "[task]",
        f"name = {toml_value(f'{org}/{suite}-' + meta['slug'])}",
        f"description = {toml_value(item['input']['prompt'][:200])}",
        f"keywords = {toml_value([suite, meta.get('product_area', ''), meta.get('intent', '')])}",
        "",
        "[metadata]",
        *(f"{k} = {toml_value(v)}" for k, v in scalar_meta.items()),
        "",
        "[verifier]",
        'environment_mode = "separate"',
        f"timeout_sec = {600.0 if suite in JUDGED else 300.0}",
    ]
    if suite in JUDGED:
        lines += [
            "",
            "[verifier.env]",
            'JUDGE_API_KEY = "${JUDGE_API_KEY:-}"',
            'JUDGE_MODEL = "${JUDGE_MODEL:-claude-sonnet-5-5}"',
            'JUDGE_BASE_URL = "${JUDGE_BASE_URL:-https://api.anthropic.com}"',
            'SKIP_JUDGE = "${SKIP_JUDGE:-}"',
        ]
    if suite in LANGFUSE_SEED:
        lines += [
            "",
            "[[verifier.collect]]",
            'service = "langfuse"',
            'command = "python /srv/server.py collect"',
            "timeout_sec = 600.0",
        ]
    lines += [
        "",
        "[agent]",
        f"timeout_sec = {float(AGENT_TIMEOUT_S)}",
        "",
        "[environment]",
        'workdir = "/app"',
        "build_timeout_sec = 900.0",
        "cpus = 2",
        "memory_mb = 4096",
        "",
    ]
    return "\n".join(lines)


def _valid_seed_fixtures() -> set[str]:
    sys.path.insert(0, str(ROOT / "fixtures/langfuse"))
    import support_desk_v1
    import trace_evaluators_v1

    return {"none", support_desk_v1.FIXTURE, *trace_evaluators_v1.FIXTURES}


def compose(suite: str, slug: str, seed_fixture: str | None = None) -> str:
    depends = ["      model-proxy:\n        condition: service_healthy"]
    services = [MODEL_PROXY.format(slug=slug, suite=suite)]
    if suite in LANGFUSE_SEED:
        seed = seed_fixture or LANGFUSE_SEED[suite]
        if seed not in _valid_seed_fixtures():
            raise ValueError(f"invalid project_fixture {seed!r}")
        depends.append("      langfuse:\n        condition: service_healthy")
        services.append(LANGFUSE_PROXY.replace("__SEED__", seed))
    return "services:\n  main:\n    depends_on:\n" + "\n".join(depends) + "\n" + "".join(services)


def expected(suite: str, item: dict, *, skip_judge: bool = False) -> dict:
    meta = item["metadata"]
    out = {
        "suite": suite,
        "slug": meta["slug"],
        "prompt": item["input"]["prompt"],
        "intent": meta.get("intent"),
        "product_area": meta.get("product_area"),
        "success_criteria": (item.get("expected_output") or {}).get("success_criteria") or [],
        "expected_output": item.get("expected_output") or {},
    }
    if meta.get("set"):
        out["set"] = meta["set"]
    if skip_judge or meta.get("skip_judge"):
        out["skip_judge"] = True
    return out


def build_task(
    suite: str,
    item: dict,
    revision: str,
    out: Path,
    org: str = DEFAULT_ORG,
    *,
    skip_judge: bool = False,
) -> None:
    slug = item["metadata"]["slug"]
    if not SLUG.match(slug):
        raise ValueError(f"invalid slug {slug!r}")
    task = out / slug
    shutil.rmtree(task, ignore_errors=True)
    env, tests = task / "environment", task / "tests"
    env.mkdir(parents=True)
    (task / "task.toml").write_text(task_toml(suite, item, revision, org))
    (task / "instruction.md").write_text(item["input"]["prompt"].rstrip() + "\n")

    (env / "Dockerfile").write_text(DOCKERFILE)
    shutil.copytree(fixture_dir(item), env / "app", ignore=IGNORE)
    (env / "docker-compose.yaml").write_text(
        compose(suite, slug, seed_fixture=item["metadata"].get("project_fixture"))
    )
    shutil.copytree(ROOT / "sidecars/model-proxy", env / "model-proxy", ignore=IGNORE)
    if suite in LANGFUSE_SEED:
        proxy = env / "langfuse-proxy"
        shutil.copytree(ROOT / "sidecars/langfuse-proxy", proxy, ignore=IGNORE)
        shutil.copy(ROOT / "fixtures/langfuse/support_desk_v1.py", proxy / "support_desk_v1.py")
        shutil.copy(ROOT / "fixtures/langfuse/trace_evaluators_v1.py", proxy / "trace_evaluators_v1.py")
        (proxy / "task.json").write_text(
            json.dumps({"slug": slug, "expected_output": item.get("expected_output") or {}}, indent=1)
        )

    shutil.copytree(ROOT / "verifiers" / suite, tests, ignore=IGNORE)
    shutil.copytree(ROOT / "verifiers/common", tests / "common", ignore=IGNORE)
    (tests / "Dockerfile").write_text(VERIFIER_DOCKERFILE)
    (tests / "test.sh").write_text(TEST_SH)
    (tests / "test.sh").chmod(0o755)
    (tests / "expected.json").write_text(
        json.dumps(expected(suite, item, skip_judge=skip_judge), indent=1, ensure_ascii=False)
    )
    (tests / "fixture_manifest.json").write_text(json.dumps(manifest(env / "app"), indent=1))


def fetch_langfuse_catalog(dataset_name: str) -> dict:
    """Fetch active items from a Langfuse dataset when the catalog lives in Langfuse rather than git."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import skill_sources

    base, auth = skill_sources._credentials()
    items, page = [], 1
    while True:
        body = skill_sources._get(base, auth, "/api/public/dataset-items",
                                  datasetName=dataset_name, page=page, limit=100)
        rows = body.get("data") or []
        for row in rows:
            if row.get("status", "ACTIVE") != "ACTIVE":
                continue
            items.append({
                "id": row["id"],
                "input": row.get("input") or {},
                "expected_output": row.get("expectedOutput") or {},
                "metadata": row.get("metadata") or {},
            })
        total_pages = int((body.get("meta") or {}).get("totalPages") or 1)
        if page >= total_pages or not rows:
            break
        page += 1
    if not items:
        raise ValueError(f"Langfuse dataset {dataset_name!r} has no active items")
    slugs = [i["metadata"]["slug"] for i in items]
    if len(set(slugs)) != len(slugs):
        raise ValueError(f"{dataset_name}: duplicate slugs")
    return {"catalog_revision": f"langfuse:{dataset_name}", "items": items}


def build_langfuse_dataset(
    suite: str,
    dataset_name: str,
    out: Path,
    org: str = DEFAULT_ORG,
    *,
    skip_judge: bool = False,
) -> tuple[str, int]:
    sys.path.insert(0, str(ROOT / "scripts"))
    import skill_sources

    catalog = fetch_langfuse_catalog(dataset_name)
    set_slug = skill_sources.tag_slug(dataset_name)
    target = out / suite / set_slug
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    for item in sorted(catalog["items"], key=lambda i: i["metadata"]["slug"]):
        build_task(suite, item, catalog["catalog_revision"], target, org, skip_judge=skip_judge)
    return set_slug, len(catalog["items"])


def build_suite(suite: str, out: Path, org: str = DEFAULT_ORG) -> int:
    shutil.rmtree(out / suite, ignore_errors=True)
    n = 0
    for set_name in sets(suite):
        catalog = load_catalog(suite, set_name)
        target = out / suite / set_name if set_name else out / suite
        target.mkdir(parents=True)
        for item in sorted(catalog["items"], key=lambda i: i["metadata"]["slug"]):
            build_task(suite, item, catalog["catalog_revision"], target, org)
        n += len(catalog["items"])
    return n


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("suites", nargs="*", metavar="SUITE", help=f"one of {SUITES}; default: all")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    unknown = set(args.suites) - set(SUITES)
    if unknown:
        parser.error(f"unknown suite(s): {sorted(unknown)}")
    for suite in args.suites or SUITES:
        n = build_suite(suite, args.out)
        print(f"{suite}: {n} tasks -> {args.out / suite}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
