"""The mcp-cost dataset: Braintrust's MCP cost-per-task benchmark as Harbor tasks.

    python scripts/mcp_cost.py compare jobs/<job> jobs/<job>   # tokens, cost and accuracy side by side

    # Only to seed a new Langfuse project (the committed catalog matches the seeded one):
    python scripts/mcp_cost.py prepare [--anchor <UTC time>]   # fetch the benchmark, build fixture and answer key
    python scripts/mcp_cost.py seed --project-id <id>          # import the fixture into a Langfuse project
    python scripts/mcp_cost.py catalog                         # rewrite datasets/mcp-cost/ for that fixture

The benchmark (https://github.com/braintrustdata/mcp-trace-query, CC BY-NC-SA 4.0) asks 20
trace-investigation questions over 4,000 public tau2-bench conversations and scores the
answers against the exports. datasets/mcp-cost/ holds what a run needs, adapted from it
under the same license: the questions with the benchmark's prompt wording, the answer key,
the tool scope (catalog.json) and the scorer (tau2_investigation_cases.py, unchanged).
``run_suite.py mcp-cost`` builds the Harbor tasks for each job from that catalog.

Seeding uses the benchmark's own code: ``prepare`` clones it at the commit pinned in
datasets/mcp-cost/upstream.json into build/mcp-cost/ (gitignored).

What this repo adds is the Harbor wrapping: the agent reaches the live Langfuse MCP server
of the seeded project through sidecars/mcp-proxy, which can replace the ``ttlMs`` caching
hint and logs every MCP request, and verifiers/mcp-cost/verify.py scores the answer with
the benchmark's scorer.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_tasks

SUITE = "mcp-cost"
SUITE_DIR = ROOT / "datasets" / SUITE
PIN = SUITE_DIR / "upstream.json"
CATALOG = SUITE_DIR / "catalog.json"
SCORER = "tau2_investigation_cases.py"
WORK = Path(os.environ.get("MCP_COST_DIR") or ROOT / "build" / SUITE)
UPSTREAM = WORK / "upstream"
FIXTURE = WORK / "fixture"
TRACES = 4000
AGENT_TIMEOUT_S = 1800
ITEM_NAMESPACE = uuid.UUID("6c1f0a2e-6f0b-4f43-9a51-3a4c5e1d7b90")

# The agent reaches the seeded project through this sidecar. The project key comes from the
# machine that runs run_suite.py (Harbor forwards host variables a compose file references)
# or from the Modal secret.
MCP_PROXY = """\
  langfuse:
    build:
      context: ./mcp-proxy
    expose:
      - "3000"
    environment:
      UPSTREAM_BASE_URL: ${MCP_COST_LANGFUSE_BASE_URL:-https://cloud.langfuse.com}
      UPSTREAM_PUBLIC_KEY: ${MCP_COST_LANGFUSE_PUBLIC_KEY:-}
      UPSTREAM_SECRET_KEY: ${MCP_COST_LANGFUSE_SECRET_KEY:-}
      MCP_TTL_MS: "__TTL__"
      MCP_TOOLS: "__TOOLS__"
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:3000/healthz', timeout=4)"]
      interval: 2s
      timeout: 5s
      retries: 15
      start_period: 3s
"""


def pin() -> dict:
    return json.loads(PIN.read_text())


def run(cmd: list[str], *, cwd: Path, env: dict | None = None) -> None:
    print("$", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, check=True)


def upstream_module(name: str):
    """Import a module of the pinned benchmark checkout (stdlib-only modules)."""
    if not (UPSTREAM / f"{name}.py").exists():
        raise SystemExit(f"{UPSTREAM} is missing: run `python scripts/mcp_cost.py prepare` first")
    if str(UPSTREAM) not in sys.path:
        sys.path.insert(0, str(UPSTREAM))
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, UPSTREAM / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- prepare and seed


def checkout() -> None:
    p = pin()
    if not (UPSTREAM / ".git").exists():
        UPSTREAM.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "clone", p["repository"], UPSTREAM], cwd=ROOT)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=UPSTREAM, text=True).strip()
    if head != p["commit"]:
        run(["git", "fetch", "origin", p["commit"]], cwd=UPSTREAM)
        run(["git", "checkout", "--detach", p["commit"]], cwd=UPSTREAM)


def prepare(anchor: str | None) -> None:
    """Fetch the benchmark and the tau2-bench exports (604 MB), build the fixture and the answer key.

    The anchor moves the conversations into an 8-hour window that ends at that time. A project
    seeded earlier needs its own anchor again (FIXTURE/anchor.txt of the machine that seeded
    it), because the questions name the window.
    """
    checkout()
    if FIXTURE.exists():
        previous = (FIXTURE / "anchor.txt").read_text().strip() if (FIXTURE / "anchor.txt").exists() else None
        if anchor in (None, previous) and (FIXTURE / "fixture-info.json").exists():
            print(f"fixture is ready in {FIXTURE} (anchor {previous})")
            return
        shutil.rmtree(FIXTURE)
    anchor = anchor or (dt.datetime.now(dt.UTC) - dt.timedelta(days=1)).isoformat()
    exports = WORK / "exports"
    run(["uv", "sync", "--locked", "--python", "3.11"], cwd=UPSTREAM)
    run(["pnpm", "install", "--frozen-lockfile"], cwd=UPSTREAM)
    run(["uv", "run", "python", "download_dataset.py", exports], cwd=UPSTREAM)
    run(["uv", "run", "python", "tau2_cohort.py", exports, FIXTURE, "--traces", str(TRACES)], cwd=UPSTREAM)
    run(["pnpm", "fixture", exports, FIXTURE, anchor, "prepare"], cwd=UPSTREAM, env=node_env())
    (FIXTURE / "anchor.txt").write_text(anchor + "\n")
    print(f"fixture and answer key are in {FIXTURE} (anchor {anchor})")


def node_env(extra: dict | None = None) -> dict:
    options = os.environ.get("NODE_OPTIONS", "")
    if "max-old-space-size" not in options:
        options = f"{options} --max-old-space-size=4096".strip()
    return {**os.environ, "NODE_OPTIONS": options, **(extra or {})}


# A Langfuse pull request with the `preview` label is deployed at this URL with its own
# database. Every preview has the same demo account, whose demo project already holds data, so
# the fixture goes into a project of its own.
PREVIEW_URL = "https://pr-{pr}.preview.langfuse.com"
PREVIEW_LOGIN = ("demo@langfuse.com", "password")
PREVIEW_PROJECT = "mcp-cost-bench"


def preview(pr: int, create: bool = False, new_project: bool = False) -> dict[str, str]:
    """URL and key of the benchmark's project in a Langfuse pull request's preview deployment.

    The key is kept in build/mcp-cost/previews/, because a secret key is shown only once. With
    create, a missing project and key are made through the demo account; with new_project, a
    further project replaces one whose import failed part of the way.
    """
    import http.cookiejar
    import urllib.error
    import urllib.parse
    import urllib.request

    base = PREVIEW_URL.format(pr=pr)
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(path: str, body: dict | None = None, form: bool = False):
        data = None if body is None else (urllib.parse.urlencode(body) if form else json.dumps(body)).encode()
        headers = {} if body is None or form else {"content-type": "application/json"}
        with opener.open(urllib.request.Request(base + path, data=data, headers=headers), timeout=60) as response:
            return json.load(response)

    try:
        call("/api/public/health")
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        raise SystemExit(
            f"the preview of Langfuse PR {pr} does not answer at {base} ({error}). It needs the `preview` label "
            "and a finished build, and previews are stopped at night and on weekends.") from error
    state = WORK / "previews" / f"pr-{pr}.json"
    if state.exists() and not new_project:
        return json.loads(state.read_text())
    if not create:
        raise SystemExit(f"no project key for the preview of PR {pr}: run `python scripts/mcp_cost.py seed --langfuse-pr {pr}`")
    call("/api/auth/callback/credentials", form=True, body={
        "csrfToken": call("/api/auth/csrf")["csrfToken"], "email": PREVIEW_LOGIN[0], "password": PREVIEW_LOGIN[1],
        "json": "true"})
    org = call("/api/auth/session")["user"]["organizations"][0]
    name = f"{PREVIEW_PROJECT}-{dt.datetime.now(dt.UTC):%m%d-%H%M}" if new_project else PREVIEW_PROJECT
    project = next((p for p in org["projects"] if p["name"] == name), None) or call(
        "/api/trpc/projects.create", {"json": {"name": name, "orgId": org["id"]}})["result"]["data"]["json"]
    key = call("/api/trpc/projectApiKeys.create",
               {"json": {"projectId": project["id"], "name": "mcp-cost"}})["result"]["data"]["json"]
    target = {"base_url": base, "project_id": project["id"], "public_key": key["publicKey"], "secret_key": key["secretKey"]}
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(target, indent=2))
    return target


# Every preview is seeded with the demo project llm-app and this key of it. Halo writes the trace
# of each of its runs, with tokens and cost, into that project (LANGFUSE_AI_FEATURES_PROJECT_ID).
PREVIEW_DEMO_KEY = ("pk-lf-1234567890", "sk-lf-1234567890")


# The demo project every preview is seeded with: where Halo is asked questions that need no project data.
PREVIEW_DEMO_PROJECT = "llm-app"


def preview_demo_project(pr: int) -> dict[str, str]:
    """URL and demo project of a Langfuse pull request's preview deployment, for Halo runs that read no project data."""
    import http.cookiejar
    import urllib.error
    import urllib.parse
    import urllib.request

    base = PREVIEW_URL.format(pr=pr)
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(path: str, form: dict | None = None):
        data = urllib.parse.urlencode(form).encode() if form else None
        with opener.open(urllib.request.Request(base + path, data=data), timeout=60) as response:
            return json.load(response)

    try:
        call("/api/auth/callback/credentials", {
            "csrfToken": call("/api/auth/csrf")["csrfToken"], "email": PREVIEW_LOGIN[0], "password": PREVIEW_LOGIN[1],
            "json": "true"})
        projects = [p for org in call("/api/auth/session")["user"]["organizations"] for p in org["projects"]]
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as error:
        raise SystemExit(
            f"the preview of Langfuse PR {pr} does not answer at {base} ({error}). It needs the `preview` label "
            "and a finished build, and previews are stopped at night and on weekends.") from error
    if not projects:
        raise SystemExit(f"the demo account has no project in the preview of PR {pr}")
    project = next((p for p in projects if p["name"] == PREVIEW_DEMO_PROJECT), projects[0])
    return {"base_url": base, "project_id": project["id"]}


def halo_env(target: dict[str, str]) -> dict[str, str]:
    """What harbor_plugins/halo_agent.py needs to run Halo on the benchmark's project of a preview."""
    return {"HALO_HOST": target["base_url"], "HALO_EMAIL": PREVIEW_LOGIN[0], "HALO_PASSWORD": PREVIEW_LOGIN[1],
            "HALO_PROJECT_ID": target["project_id"],
            "HALO_TRACES_PUBLIC_KEY": PREVIEW_DEMO_KEY[0], "HALO_TRACES_SECRET_KEY": PREVIEW_DEMO_KEY[1]}


def observation_count(project_id: str | None, info: dict) -> int:
    """Observations in the fixture's time window, from the Metrics API."""
    import base64
    import urllib.parse
    import urllib.request

    base = os.environ.get("LANGFUSE_BASE_URL", "https://cloud.langfuse.com").rstrip("/")
    keys = (os.environ.get("LANGFUSE_PUBLIC_KEY", "pk-lf-placeholder"), os.environ.get("LANGFUSE_SECRET_KEY", "sk-lf-placeholder"))
    start = dt.datetime.fromisoformat(info["from"]) - dt.timedelta(hours=1)
    end = dt.datetime.fromisoformat(info["to"]) + dt.timedelta(hours=1)
    query = {"view": "observations", "metrics": [{"measure": "count", "aggregation": "count"}], "dimensions": [],
             "filters": [], "fromTimestamp": start.isoformat(), "toTimestamp": end.isoformat()}
    request = urllib.request.Request(
        f"{base}/api/public/v2/metrics?query={urllib.parse.quote(json.dumps(query))}",
        headers={"Authorization": "Basic " + base64.b64encode(":".join(keys).encode()).decode(),
                 **({"langfuse-project-id": project_id} if project_id else {})})
    with urllib.request.urlopen(request, timeout=60) as response:
        return int(json.load(response)["data"][0]["count_count"])


def seed(project_id: str | None, wait_minutes: int) -> None:
    """Import the fixture into an empty Langfuse project with the benchmark's own seeder.

    Credentials: LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY (LANGFUSE_BASE_URL, default Langfuse
    Cloud). An organization key needs --project-id; so does a proxy that adds the key on the way
    out, in which case the keys can be placeholders.

    Seed a project once. Importing the fixture a second time leaves duplicate observations on
    Langfuse Cloud, and the answer key no longer matches; start over with a new project instead.
    """
    if not (FIXTURE / "fixture-info.json").exists():
        raise SystemExit("run `python scripts/mcp_cost.py prepare` first")
    info = fixture_info()
    existing = observation_count(project_id, info)
    if existing:
        raise SystemExit(f"the project already holds {existing} observations in the fixture window; use an empty project")
    anchor = (FIXTURE / "anchor.txt").read_text().strip()
    env = node_env({
        "LANGFUSE_HOST_URL": os.environ.get("LANGFUSE_BASE_URL", "https://cloud.langfuse.com"),
        "LANGFUSE_PUBLIC_KEY": os.environ.get("LANGFUSE_PUBLIC_KEY", "pk-lf-placeholder"),
        "LANGFUSE_SECRET_KEY": os.environ.get("LANGFUSE_SECRET_KEY", "sk-lf-placeholder"),
        "NODE_USE_ENV_PROXY": "1",
        "SEED_EXPECTED_SPANS": str(info["spans"]),
    })
    env["NODE_OPTIONS"] += f" --import {SUITE_DIR / 'seed-preload.mjs'}"
    if project_id:
        env["LANGFUSE_PROJECT_ID"] = project_id
    (FIXTURE / "langfuse.json").unlink(missing_ok=True)
    run(["pnpm", "fixture", WORK / "exports", FIXTURE, anchor, "langfuse"], cwd=UPSTREAM, env=env)
    # Langfuse Cloud shows one more observation per trace (the trace itself) than a self-hosted
    # 4.x instance, and takes several minutes to make everything queryable.
    complete = (info["spans"], info["spans"] + info["traces"])
    deadline = time.monotonic() + wait_minutes * 60
    while True:
        seen = observation_count(project_id, info)
        print(f"{seen} of {complete[0]} (or {complete[1]}) observations are queryable", flush=True)
        if seen in complete:
            print("the project is seeded")
            return
        if seen > complete[1]:
            raise SystemExit("the project holds more observations than the fixture: seed a new, empty project")
        if time.monotonic() > deadline:
            raise SystemExit("not everything is queryable yet; check the count again later before running the benchmark")
        time.sleep(60)


def fixture_info() -> dict:
    return json.loads((FIXTURE / "fixture-info.json").read_text())


# --------------------------------------------------------------------------- build


def write_catalog() -> None:
    """Rewrite datasets/mcp-cost/ from the prepared fixture: questions, answer key, tool scope, scorer."""
    info_path = FIXTURE / "fixture-info.json"
    if not info_path.exists():
        raise SystemExit(f"{info_path} is missing: run `python scripts/mcp_cost.py prepare` first")
    info = json.loads(info_path.read_text())
    cohort = json.loads((FIXTURE / "cohort.json").read_text())
    runner = upstream_module("tau2_mcp_run")
    entries = []
    for slug, case in cohort["questions"].items():
        prompt = runner.question_prompt("langfuse", info, case["question"])
        # The benchmark's Claude Code runner asks for the answer this way.
        prompt += "\n\nReturn one JSON object matching this exact schema. " + json.dumps(
            case["schema"], separators=(",", ":"))
        entries.append({
            "id": str(uuid.uuid5(ITEM_NAMESPACE, slug)),
            "input": {"prompt": prompt},
            "expected_output": {"required": case["schema"]["required"], "answer": cohort["answer_key"][slug]},
            "metadata": {"slug": slug, "intent": "read", "product_area": "mcp"},
        })
    catalog = {
        "name": "agent-testing-mcp-cost",
        "catalog_revision": f"mcp-trace-query@{pin()['commit'][:12]}",
        "source": {**pin(), "attribution": "Adapted from the MCP cost-per-task benchmark by Braintrust Data, Inc."},
        "fixture": {"anchor": (FIXTURE / "anchor.txt").read_text().strip(), "from": info["from"], "to": info["to"],
                    "traces": info["traces"], "spans": info["spans"], "archive_sha256": info["sha256"],
                    "cohort_sha256": info["cohortSha256"]},
        "tools": list(runner.scope["langfuse"]),
        "items": entries,
    }
    CATALOG.write_text(json.dumps(catalog, indent=1, ensure_ascii=False) + "\n")
    shutil.copy(UPSTREAM / SCORER, SUITE_DIR / SCORER)
    shutil.copy(UPSTREAM / "LICENSE", SUITE_DIR / "LICENSE")
    print(f"wrote {CATALOG.relative_to(ROOT)} ({len(entries)} questions), {SCORER} and LICENSE")


def catalog() -> dict:
    return json.loads(CATALOG.read_text())


def tool_scope(tools: str) -> list[str]:
    """bench: the benchmark's Langfuse tools; all: every tool the server offers; else a comma list."""
    if tools == "all":
        return []
    if tools == "bench":
        return list(catalog()["tools"])
    return [t.strip() for t in tools.split(",") if t.strip()]


def items() -> list[dict]:
    return catalog()["items"]


def task_toml(item: dict) -> str:
    cat = catalog()
    meta = {"suite": SUITE, "catalog_revision": cat["catalog_revision"], "item_id": item["id"], **item["metadata"],
            "upstream_commit": cat["source"]["commit"], "cohort_sha256": cat["fixture"]["cohort_sha256"]}
    slug = item["metadata"]["slug"]
    return "\n".join([
        'schema_version = "1.4"',
        "artifacts = [",
        f'  {{ source = "/app", destination = "workspace", exclude = {build_tasks.EXCLUDE} }},',
        '  { source = "/logs/agent", destination = "agent" },',
        '  { source = "/harness/out", service = "langfuse", destination = "harness" },',
        "]",
        "",
        "[task]",
        f"name = {build_tasks.toml_value(f'{build_tasks.DEFAULT_ORG}/{SUITE}-{slug}')}",
        f"description = {build_tasks.toml_value('MCP cost-per-task benchmark question ' + slug)}",
        f"keywords = {build_tasks.toml_value([SUITE, 'mcp', 'read'])}",
        "",
        "[metadata]",
        *(f"{k} = {build_tasks.toml_value(v)}" for k, v in meta.items()),
        "",
        "[verifier]",
        'environment_mode = "separate"',
        "timeout_sec = 300.0",
        "",
        "[[verifier.collect]]",
        'service = "langfuse"',
        'command = "python /srv/server.py collect"',
        "timeout_sec = 120.0",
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
    ])


def compose(ttl_ms: int | None, tools: list[str]) -> str:
    proxy = MCP_PROXY.replace("__TTL__", "" if ttl_ms is None else str(ttl_ms)).replace("__TOOLS__", ",".join(tools))
    return ("services:\n  main:\n    depends_on:\n"
            "      model-proxy:\n        condition: service_healthy\n"
            "      langfuse:\n        condition: service_healthy\n"
            + build_tasks.MODEL_PROXY.format(slug="", suite=SUITE) + proxy)


def build_task(item: dict, out: Path, ttl_ms: int | None, tools: list[str]) -> None:
    slug = item["metadata"]["slug"]
    if not build_tasks.SLUG.match(slug):
        raise ValueError(f"invalid slug {slug!r}")
    task = out / slug
    shutil.rmtree(task, ignore_errors=True)
    env, tests = task / "environment", task / "tests"
    env.mkdir(parents=True)
    (task / "task.toml").write_text(task_toml(item))
    (task / "instruction.md").write_text(item["input"]["prompt"].rstrip() + "\n")
    (env / "Dockerfile").write_text(build_tasks.DOCKERFILE)
    shutil.copytree(ROOT / "fixtures/workspaces" / build_tasks.DEFAULT_FIXTURE, env / "app", ignore=build_tasks.IGNORE)
    (env / "docker-compose.yaml").write_text(compose(ttl_ms, tools))
    shutil.copytree(ROOT / "sidecars/model-proxy", env / "model-proxy", ignore=build_tasks.IGNORE)
    shutil.copytree(ROOT / "sidecars/mcp-proxy", env / "mcp-proxy", ignore=build_tasks.IGNORE)

    shutil.copytree(ROOT / "verifiers" / SUITE, tests, ignore=build_tasks.IGNORE)
    shutil.copytree(ROOT / "verifiers/common", tests / "common", ignore=build_tasks.IGNORE)
    # The benchmark's scorer and this question's answer: verifier image only.
    shutil.copy(SUITE_DIR / SCORER, tests / SCORER)
    (tests / "Dockerfile").write_text(build_tasks.VERIFIER_DOCKERFILE)
    (tests / "test.sh").write_text(build_tasks.TEST_SH)
    (tests / "test.sh").chmod(0o755)
    (tests / "expected.json").write_text(json.dumps({
        "suite": SUITE, "slug": slug, "prompt": item["input"]["prompt"], "intent": "read", "product_area": "mcp",
        "expected_output": item["expected_output"],
        "variant": {"ttl_ms": ttl_ms, "tools": tools},
    }, indent=1, ensure_ascii=False))
    (tests / "fixture_manifest.json").write_text(json.dumps(build_tasks.manifest(env / "app"), indent=1))


def build_suite(out: Path, ttl_ms: int | None = None, tools: str = "bench") -> int:
    """Build the tasks of one job into out/mcp-cost/. ttl_ms None: the server's own ttlMs."""
    scope = tool_scope(tools)
    target = out / SUITE
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    built = items()
    for item in built:
        build_task(item, target, ttl_ms, scope)
    return len(built)


def slugs() -> list[str]:
    return [item["metadata"]["slug"] for item in items()]


# --------------------------------------------------------------------------- compare


def load_job(job: Path) -> dict[str, dict]:
    """task slug -> metrics of its trial (the last attempt wins), from Harbor's output."""
    trials = {}
    for trial in sorted(p for p in job.iterdir() if p.is_dir() and "__" in p.name):
        row: dict = {"trial": trial.name}
        if (trial / "result.json").exists():
            result = json.loads((trial / "result.json").read_text())
            agent = result.get("agent_result") or {}
            row.update(input_tokens=agent.get("n_input_tokens"), cache_tokens=agent.get("n_cache_tokens"),
                       output_tokens=agent.get("n_output_tokens"), cost_usd=agent.get("cost_usd"))
            started, finished = (result.get("agent_execution") or {}).get("started_at"), (
                result.get("agent_execution") or {}).get("finished_at")
            if started and finished:
                row["seconds"] = (dt.datetime.fromisoformat(finished) - dt.datetime.fromisoformat(started)).total_seconds()
        if (trial / "verifier/reward.json").exists():
            row.update(json.loads((trial / "verifier/reward.json").read_text()))
        if (trial / "verifier/details.json").exists():
            row.update((json.loads((trial / "verifier/details.json").read_text()).get("categorical") or {}))
        trials[trial.name.split("__")[0]] = row
    return trials


SUMS = [("correct", "correct answers"), ("cost_usd", "model cost (USD)"), ("input_tokens", "input tokens (incl. cached)"),
        ("cache_tokens", "cached input tokens"), ("output_tokens", "output tokens"),
        ("mcp_tool_calls", "MCP tool calls"), ("mcp_tool_call_errors", "MCP tool call errors"),
        ("mcp_tool_result_bytes", "MCP tool result bytes"), ("mcp_tools_list_requests", "tools/list requests"),
        ("mcp_tools_list_bytes", "tools/list bytes"), ("mcp_requests", "MCP requests")]


def job_summary(trials: dict[str, dict]) -> dict:
    out: dict = {"trials": len(trials)}
    for key, _ in SUMS:
        values = [t[key] for t in trials.values() if t.get(key) is not None]
        out[key] = round(sum(values), 4) if values else None
    seconds = [t["seconds"] for t in trials.values() if t.get("seconds") is not None]
    out["median_seconds"] = round(statistics.median(seconds), 1) if seconds else None
    correct = out.get("correct") or 0
    out["cost_per_correct"] = round(out["cost_usd"] / correct, 4) if correct and out.get("cost_usd") else None
    for key in ("mcp_protocol_version", "mcp_ttl_ms"):
        out[key] = sorted({str(t[key]) for t in trials.values() if t.get(key) is not None})
    return out


def fmt(value) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, list):
        return ", ".join(value) or "n/a"
    if isinstance(value, float) and not value.is_integer():
        return f"{value:,.4f}".rstrip("0").rstrip(".")
    return f"{int(value):,}" if isinstance(value, (int, float)) else str(value)


def compare(jobs: list[Path], by_task: bool, as_json: bool) -> None:
    loaded = {job.name: load_job(job) for job in jobs}
    summaries = {name: job_summary(trials) for name, trials in loaded.items()}
    if as_json:
        print(json.dumps({"jobs": summaries, "trials": loaded}, indent=2))
        return
    rows = [("trials", "trials"), *SUMS, ("cost_per_correct", "cost per correct answer (USD)"),
            ("median_seconds", "median agent seconds"), ("mcp_protocol_version", "MCP protocol version"),
            ("mcp_ttl_ms", "ttlMs sent to the agent")]
    print("| Metric | " + " | ".join(loaded) + " |")
    print("|---|" + "---:|" * len(loaded))
    for key, label in rows:
        print(f"| {label} | " + " | ".join(fmt(summaries[name].get(key)) for name in loaded) + " |")
    if by_task:
        print("\n| Task | " + " | ".join(f"{name}: correct / cost / input tok / tools/list" for name in loaded) + " |")
        print("|---|" + "---|" * len(loaded))
        for task in sorted({t for trials in loaded.values() for t in trials}):
            cells = []
            for trials in loaded.values():
                t = trials.get(task) or {}
                cells.append(" / ".join(fmt(t.get(k)) for k in ("correct", "cost_usd", "input_tokens", "mcp_tools_list_requests")))
            print(f"| {task} | " + " | ".join(cells) + " |")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare", help="fetch the benchmark and build the fixture and answer key")
    p.add_argument("--anchor", help="UTC time the 8-hour data window ends at (default: now minus one day)")
    p = sub.add_parser("seed", help="import the fixture into an empty Langfuse project")
    p.add_argument("--project-id", help="target project, for an organization key")
    p.add_argument("--langfuse-pr", type=int, help="seed a project in the preview deployment of this Langfuse pull request")
    p.add_argument("--new-project", action="store_true",
                   help="with --langfuse-pr: start over in a further project, after an import that failed part of the way")
    p.add_argument("--wait-minutes", type=int, default=45, help="how long to wait for the data to become queryable")
    sub.add_parser("catalog", help="rewrite datasets/mcp-cost/ from the prepared fixture")
    p = sub.add_parser("compare", help="compare jobs: tokens, cost, accuracy and MCP traffic")
    p.add_argument("jobs", nargs="+", type=Path)
    p.add_argument("--by-task", action="store_true")
    p.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.anchor)
    elif args.command == "seed":
        if args.langfuse_pr:
            target = preview(args.langfuse_pr, create=True, new_project=args.new_project)
            os.environ.update(LANGFUSE_BASE_URL=target["base_url"], LANGFUSE_PUBLIC_KEY=target["public_key"],
                              LANGFUSE_SECRET_KEY=target["secret_key"])
        seed(args.project_id, args.wait_minutes)
    elif args.command == "catalog":
        write_catalog()
    else:
        compare(args.jobs, args.by_task, args.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
