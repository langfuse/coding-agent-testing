"""Run a dataset with Harbor: one job per agent (and access mode, or skill).

    python scripts/run_suite.py discovery --agent claude-code
    python scripts/run_suite.py skills --set prompt-migration                         # baseline
    python scripts/run_suite.py skills --set prompt-migration --skill langfuse:langfuse@staging
    python scripts/run_suite.py usage --agent claude-code --access mcp --tasks debug-refund-failures
    python scripts/run_suite.py mcp-cost --agent claude-code                          # the live MCP server
    python scripts/run_suite.py mcp-cost --agent claude-code --ttl-ms 3600000         # same, ttlMs replaced
    python scripts/run_suite.py mcp-cost --agent halo --langfuse-pr 123               # Halo, in a PR preview
    python scripts/run_suite.py langfuse-knowledge --agent ask-ai                     # Ask AI, the docs assistant
    python scripts/run_suite.py langfuse-knowledge --agent ask-ai --ask-ai-site       # same, as langfuse.com asks it
    python scripts/run_suite.py langfuse-knowledge --agent halo --langfuse-pr 123

--skill takes a Langfuse-managed skill (langfuse:<name>[@<label>|@v<N>]), a GitHub
source (langfuse/skills@<ref>) or a local folder; see scripts/skill_sources.py.

It points Harbor at the dataset's tasks (discovery and usage: committed in datasets/;
skills, a group of datasets picked with --set, langfuse-knowledge and mcp-cost: built for the job from their catalogs), writes the job config to
build/configs/<job>.json and runs `harbor run` with the Langfuse plugin for Harbor
(harbor_plugins/agent_testing_langfuse.py): each trial's agent trajectory becomes a
Langfuse trace with the trial's results as scores, tagged with the job via
HARBOR_TRACE_METADATA, and each job an experiment run on agent-testing/<dataset>.
Results land in jobs/<job>/ and in Langfuse.

Host environment (all optional; see .env.example):
  LANGFUSE_GATEWAY_KEY            the one model key: every agent model call (Anthropic and OpenAI
                                  models through the Langfuse AI Gateway) and the judge. On Modal
                                  without it here, it comes from the Modal secret.
  LANGFUSE_GATEWAY_HOST           default https://gateway.cloud.langfuse.com (US: https://us.gateway.cloud.langfuse.com)
  LANGFUSE_PUBLIC_KEY / _SECRET_KEY / _BASE_URL
                                  the one Langfuse key, for results and Langfuse-managed skills. An
                                  organization key needs the project IDs below; without a key here,
                                  a proxy is expected to add the organization key on the way out.
  RESULTS_LANGFUSE_PROJECT_ID     project the traces and scores go to (default code-agent-testing
                                  without a key here; none: send nothing)
  SKILLS_LANGFUSE_PROJECT_ID      project holding Langfuse-managed skills (default: the results project)
  JUDGE_MODEL                     judge model, default claude-sonnet-5-5
  MCP_COST_LANGFUSE_PUBLIC_KEY / _SECRET_KEY (_BASE_URL)
                                  mcp-cost: a key of the seeded Langfuse project, for the mcp-proxy
                                  sidecar. On Modal without it here, it comes from the Modal secret.
  MODAL_ORG_SECRET / --modal-secret   Modal secret attached to every trial on Modal (default
                                  agent-testing): the organization key (LANGFUSE_* or LANGFUSE_ORG_*,
                                  for the usage and skills sidecar) and LANGFUSE_GATEWAY_KEY
  MODAL_TOKEN_ID / MODAL_TOKEN_SECRET or a Modal profile    for --env modal
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_tasks
import mcp_cost
import skill_sources

DATASETS_DIR = ROOT / "datasets"
# Datasets whose tasks are committed as Harbor tasks in datasets/<dataset>/<slug>/.
COMMITTED = ("discovery", "usage")
# Datasets whose tasks scripts/build_tasks.py builds from catalogs for each job.
BUILT = (*build_tasks.SUITES, mcp_cost.SUITE)
DATASETS = (*COMMITTED, *BUILT)


def task_dirs(dataset: str) -> list[Path]:
    """The task folders of a committed dataset."""
    return sorted(p.parent for p in (DATASETS_DIR / dataset).glob("*/task.toml"))

PROXY = "http://model-proxy:8080"
LANGFUSE_URL = "http://langfuse:3000"
PLACEHOLDER = ("pk-lf-sandbox", "sk-lf-sandbox")
DEFAULT_SKILL = "langfuse/skills"  # usage --access skill without --skill
DEFAULT_MODELS = {"claude-code": "anthropic/claude-sonnet-5-5", "codex": "openai/gpt-5.5",
                  # Halo runs on its deployment's model; this only labels the results (--model).
                  "halo": "anthropic/claude-opus-5-5",
                  # Ask AI runs on Inkeep's model of this name.
                  "ask-ai": "inkeep/inkeep-qa-expert"}
# Halo, the Langfuse in-app assistant: runs inside a Langfuse deployment (harbor_plugins/halo_agent.py).
HALO = "halo"
# Langfuse caps a user's active Halo runs at 5.
HALO_MAX_CONCURRENCY = 4
# Ask AI, the docs assistant on langfuse.com, hosted by Inkeep (harbor_plugins/ask_ai_agent.py).
ASK_AI = "ask-ai"
# --ask-ai-site: ask through the docs site's chat route, which picks the model and adds its rules.
ASK_AI_SITE = "https://langfuse.com"
ASK_AI_SITE_MODEL = "langfuse-docs/docs-site"
KNOWLEDGE = "langfuse-knowledge"
# Datasets Halo can run: it needs a pull request preview (--langfuse-pr).
HALO_DATASETS = (mcp_cost.SUITE, KNOWLEDGE)
ACCESS_MODES = ("env", "mcp", "skill")


DEFAULT_MODAL_SECRET = "agent-testing"
# Model keys reach only model-proxy (as MODEL_PROXY_*) and the judge, never an agent's environment.
PROVIDER_VARS = ("LANGFUSE_GATEWAY_KEY", "LANGFUSE_GATEWAY_HOST")


def gateway() -> str:
    return (os.environ.get("LANGFUSE_GATEWAY_HOST") or "https://gateway.cloud.langfuse.com").rstrip("/")


def gateway_key() -> str:
    """The gateway key on this machine; empty on Modal means the Modal secret's LANGFUSE_GATEWAY_KEY."""
    return os.environ.get("LANGFUSE_GATEWAY_KEY", "")


def agent_config(agent: str, model: str, access: str | None, skill: str | None) -> dict:
    env: dict[str, str] = {}
    if agent == HALO:
        # The name labels the results (experiment run, trace); Harbor loads the class from import_path.
        return {"name": HALO, "import_path": "halo_agent:HaloAgent", "model_name": model}
    if agent == ASK_AI:
        return {"name": ASK_AI, "import_path": "ask_ai_agent:AskAiAgent", "model_name": model}
    if agent == "claude-code":
        env.update(ANTHROPIC_BASE_URL=f"{PROXY}/anthropic", ANTHROPIC_API_KEY="placeholder")
    elif agent == "codex":
        env.update(OPENAI_BASE_URL=f"{PROXY}/openai/v1", OPENAI_API_KEY="placeholder")
    cfg: dict = {"name": agent, "model_name": model, "env": env}
    if access in ("env", "skill"):
        env.update(LANGFUSE_BASE_URL=LANGFUSE_URL, LANGFUSE_PUBLIC_KEY=PLACEHOLDER[0],
                   LANGFUSE_SECRET_KEY=PLACEHOLDER[1])
    if skill:
        cfg["skills"] = [skill]
    if access == "mcp":
        # Harbor requires credentials in MCP headers as ${VAR}; main() exports the placeholder token.
        cfg["mcp_servers"] = [{"name": "langfuse", "transport": "streamable-http",
                               "url": f"{LANGFUSE_URL}/api/public/mcp",
                               "headers": {"Authorization": "Basic ${LANGFUSE_MCP_TOKEN}"}}]
    return cfg


def job_config(args, job_name: str, skill: str | None, tasks_dir: Path | None) -> dict:
    root = tasks_dir / args.dataset / (args.set or "") if tasks_dir else DATASETS_DIR / args.dataset
    entry: dict = {"path": str(root)}
    if args.tasks:
        entry["task_names"] = args.tasks
    cfg = {
        "job_name": job_name,
        "n_attempts": args.attempts,
        "n_concurrent_trials": args.concurrency,
        "datasets": [entry],
        "agents": [agent_config(args.agent, args.model or DEFAULT_MODELS[args.agent], args.access, skill)],
    }
    cfg.setdefault("jobs_dir", str(ROOT / "jobs"))
    env = cfg.setdefault("environment", {})
    env.setdefault("type", args.env)
    if env["type"] == "modal" and args.modal_secret:
        secrets = env.setdefault("kwargs", {}).setdefault("secrets", [])
        if args.modal_secret not in secrets:
            secrets.append(args.modal_secret)
    return cfg


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("dataset", choices=DATASETS)
    p.add_argument("--agent", choices=sorted(DEFAULT_MODELS), default="claude-code")
    p.add_argument("--model", help="Harbor model name, e.g. anthropic/claude-sonnet-5-5")
    p.add_argument("--access", choices=ACCESS_MODES,
                   help="how the agent reaches Langfuse (usage: required; skills: default env)")
    p.add_argument("--set", help="skills: which set, e.g. prompt-migration")
    p.add_argument("--langfuse-dataset",
                   help="skills: build tasks directly from this Langfuse dataset name instead of datasets/skills/")
    p.add_argument("--no-judge", action="store_true", help="skills: skip the LLM judge in the verifier")
    p.add_argument("--skill", help="skill to install: langfuse:<name>[@<label>|@v<N>], <org>/<repo>[@<ref>] or ./path")
    p.add_argument("--ttl-ms", type=int,
                   help="mcp-cost: ttlMs the agent is sent on MCP list results (default: the server's own value)")
    p.add_argument("--mcp-tools", default="bench",
                   help="mcp-cost: tools the agent sees: bench (the benchmark's scope), all, or a comma list")
    p.add_argument("--langfuse-pr", type=int,
                   help="mcp-cost: run against the preview deployment of this Langfuse pull request, "
                        "seeded with `mcp_cost.py seed --langfuse-pr`, instead of Langfuse Cloud")
    p.add_argument("--ask-ai-site", nargs="?", const=ASK_AI_SITE, metavar="URL",
                   help=f"ask-ai: ask through the chat route of the docs site (default {ASK_AI_SITE}), "
                        "as its visitors do, instead of Inkeep's API")
    p.add_argument("--tasks", nargs="+", help="task slugs to run (default: all)")
    p.add_argument("--attempts", type=int, default=1)
    p.add_argument("--concurrency", "-n", type=int, default=4)
    p.add_argument("--env", default="modal", help="Harbor environment type (modal, docker, ...)")
    p.add_argument("--modal-secret", default=os.environ.get("MODAL_ORG_SECRET", DEFAULT_MODAL_SECRET),
                   help="Modal secret for every trial: LANGFUSE_* org key, LANGFUSE_GATEWAY_KEY")
    p.add_argument("--job-name")
    p.add_argument("--dry-run", action="store_true", help="write the job config and print the command only")
    args = p.parse_args()

    if args.dataset == "usage" and not args.access:
        p.error("usage needs --access env|mcp|skill")
    if args.dataset in ("discovery", KNOWLEDGE) and (args.access or args.skill):
        p.error("--access and --skill apply to the usage and skills datasets")
    if args.dataset == "skills":
        sets = build_tasks.sets("skills")
        if args.langfuse_dataset and args.set:
            p.error("--set and --langfuse-dataset are mutually exclusive")
        if args.langfuse_dataset:
            args.set = skill_sources.tag_slug(args.langfuse_dataset)
        elif args.set not in sets:
            p.error(f"skills needs --set, one of: {', '.join(sets)} (or --langfuse-dataset)")
        if args.access == "skill":
            p.error("for the skills dataset, pass the skill with --skill (access env or mcp)")
        args.access = args.access or "env"
    elif args.set or args.langfuse_dataset or args.no_judge:
        p.error("--set, --langfuse-dataset and --no-judge apply to the skills dataset")
    if args.dataset == mcp_cost.SUITE:
        if args.access not in (None, "mcp") or args.skill:
            p.error("mcp-cost runs with MCP access and no skill")
        args.access = "mcp"
        if args.agent == HALO and (args.ttl_ms is not None or args.mcp_tools != "bench"):
            p.error("--ttl-ms and --mcp-tools do not apply to halo: it calls Langfuse's MCP tools inside the deployment")
        if args.ttl_ms is not None and args.ttl_ms < 0:
            p.error("--ttl-ms must be 0 or more")
        unknown = sorted(set(args.tasks or []) - set(mcp_cost.slugs()))
        if unknown:
            p.error(f"unknown task(s) {', '.join(unknown)} in datasets/mcp-cost/catalog.json")
    elif args.ttl_ms is not None or args.mcp_tools != "bench":
        p.error("--ttl-ms and --mcp-tools apply to the mcp-cost dataset")
    elif args.langfuse_pr and not (args.dataset == KNOWLEDGE and args.agent == HALO):
        p.error("--langfuse-pr applies to the mcp-cost dataset, and to langfuse-knowledge with --agent halo")
    if args.agent == HALO and args.dataset not in HALO_DATASETS:
        p.error(f"--agent halo runs these datasets only: {', '.join(HALO_DATASETS)}")
    if args.agent == HALO and not args.langfuse_pr:
        p.error("--agent halo needs --langfuse-pr: Halo runs in the preview deployment of a Langfuse pull request")
    if args.agent == ASK_AI and args.dataset != KNOWLEDGE:
        p.error(f"--agent ask-ai runs the {KNOWLEDGE} dataset only")
    if args.ask_ai_site and args.agent != ASK_AI:
        p.error("--ask-ai-site applies to --agent ask-ai")
    if args.ask_ai_site and not args.model:
        args.model = ASK_AI_SITE_MODEL
    if args.agent == HALO and args.concurrency > HALO_MAX_CONCURRENCY:
        print(f"halo: concurrency {args.concurrency} lowered to {HALO_MAX_CONCURRENCY} (active runs per user)")
        args.concurrency = HALO_MAX_CONCURRENCY
    if args.tasks and args.dataset in COMMITTED:
        unknown = sorted(set(args.tasks) - {t.name for t in task_dirs(args.dataset)})
        if unknown:
            p.error(f"unknown task(s) {', '.join(unknown)} in datasets/{args.dataset}")
    modal_secret = args.modal_secret if args.env == "modal" else None
    key = gateway_key()
    if not (key or modal_secret) and not args.dry_run:
        p.error(f"set LANGFUSE_GATEWAY_KEY: model-proxy needs it for {args.agent} outside Modal")

    spec = args.skill or (DEFAULT_SKILL if args.access == "skill" else None)
    skill = skill_sources.resolve(spec) if spec else None
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%d-%H%M")
    parts = [args.set, args.agent, args.access if args.dataset not in BUILT else None]
    if args.dataset == mcp_cost.SUITE:
        parts.append(f"pr{args.langfuse_pr}" if args.langfuse_pr else None)
        parts.append(None if args.agent == HALO else "live" if args.ttl_ms is None else f"ttl{args.ttl_ms}")
        parts.append(None if args.mcp_tools == "bench" else "all-tools" if args.mcp_tools == "all" else "custom-tools")
    if args.dataset == KNOWLEDGE and args.langfuse_pr:
        parts.append(f"pr{args.langfuse_pr}")
    if args.ask_ai_site:
        parts.append("site")
    if args.dataset == "skills":
        parts.append(skill_sources.tag_slug(skill.tag) if skill else "baseline")
    variant = "-".join(filter(None, parts))
    job_name = args.job_name or f"{args.dataset}-{variant}-{stamp}"

    # Discovery and usage run from their committed tasks in datasets/. A built dataset
    # (skills) gets its own copy of the tasks for each job, so jobs can run side by
    # side and a rebuild never touches tasks a running job is using.
    tasks_dir = None
    if args.dataset in BUILT:
        tasks_dir = ROOT / "build/runs" / job_name
        if args.dataset == mcp_cost.SUITE:
            mcp_cost.build_suite(tasks_dir, args.ttl_ms, args.mcp_tools)
        elif args.langfuse_dataset:
            build_tasks.build_langfuse_dataset("skills", args.langfuse_dataset, tasks_dir, skip_judge=args.no_judge)
        else:
            build_tasks.build_suite(args.dataset, tasks_dir)
    cfg = job_config(args, job_name, skill.source if skill else None, tasks_dir)
    cfg_path = ROOT / "build/configs" / f"{job_name}.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(cfg, indent=2))
    if skill:
        cfg_path.with_suffix(".skill.json").write_text(json.dumps(skill.info, indent=2))
        print(f"skill {skill.tag}")

    metadata = {"harbor_job": job_name, "harbor_suite": args.dataset, "harbor_set": args.set or "",
                "harbor_agent": args.agent, "harbor_access": args.access or "",
                "harbor_skill": skill.tag if skill else ("none" if args.dataset == "skills" else "")}
    if args.dataset == mcp_cost.SUITE:
        metadata.update(mcp_ttl_ms="live" if args.ttl_ms is None else str(args.ttl_ms),
                        mcp_tools=args.mcp_tools if args.mcp_tools in ("bench", "all") else "custom",
                        langfuse_pr=str(args.langfuse_pr or ""))
    if args.dataset == KNOWLEDGE and args.langfuse_pr:
        metadata.update(langfuse_pr=str(args.langfuse_pr))
    if args.ask_ai_site:
        metadata.update(ask_ai_site=args.ask_ai_site.split("//")[-1].rstrip("/"))
    env = {k: v for k, v in os.environ.items() if k not in PROVIDER_VARS}
    env.pop("ASK_AI_SITE_URL", None)
    env.pop("HARBOR_LANGFUSE_DATASET", None)
    env.pop("SKIP_JUDGE", None)
    if args.ask_ai_site:
        env["ASK_AI_SITE_URL"] = args.ask_ai_site
    if args.langfuse_dataset:
        env["HARBOR_LANGFUSE_DATASET"] = args.langfuse_dataset
    if args.no_judge:
        env["SKIP_JUDGE"] = "1"
    # The Langfuse key on this machine is for the results plugin. On Modal, Harbor would forward
    # host values of the LANGFUSE_* names the compose files use and they would win over the Modal
    # secret's organization key, so the plugin gets it under RESULTS_LANGFUSE_* instead.
    for name in ("PUBLIC_KEY", "SECRET_KEY", "BASE_URL"):
        value = env.pop("LANGFUSE_" + name, None) if modal_secret else env.get("LANGFUSE_" + name)
        env.pop("RESULTS_LANGFUSE_" + name, None)
        if value:
            env["RESULTS_LANGFUSE_" + name] = value
    env = {
        **env,
        "HARBOR_TELEMETRY": "off",
        "MODEL_PROXY_ANTHROPIC_URL": gateway() + "/anthropic",
        "MODEL_PROXY_ANTHROPIC_KEY": key,
        "MODEL_PROXY_OPENAI_URL": gateway() + "/openai",
        "MODEL_PROXY_OPENAI_KEY": key,
        "HARBOR_TRACE_METADATA": ",".join(f"{k}:{v}" for k, v in metadata.items() if v),
        "JUDGE_API_KEY": key,
        "JUDGE_BASE_URL": gateway() + "/anthropic",
        # Placeholder keys for the langfuse sidecar's MCP endpoint, as Basic auth.
        "LANGFUSE_MCP_TOKEN": base64.b64encode(":".join(PLACEHOLDER).encode()).decode(),
        "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT / "harbor_plugins"), os.environ.get("PYTHONPATH")])),
    }
    if args.langfuse_pr and args.dataset == KNOWLEDGE:
        # Knowledge questions read no project data: Halo is asked in the preview's demo project.
        target = ({"base_url": mcp_cost.PREVIEW_URL.format(pr=args.langfuse_pr)} if args.dry_run
                  else mcp_cost.preview_demo_project(args.langfuse_pr))
        if not args.dry_run:
            env.update(mcp_cost.halo_env(target))
        print(f"Langfuse PR {args.langfuse_pr}: {target['base_url']}")
    elif args.langfuse_pr:
        # The mcp-proxy sidecar reads its upstream from these; Harbor forwards them to the sandbox.
        if args.dry_run:
            target = {"base_url": mcp_cost.PREVIEW_URL.format(pr=args.langfuse_pr)}
        else:
            target = mcp_cost.preview(args.langfuse_pr)
            env.update(MCP_COST_LANGFUSE_BASE_URL=target["base_url"], MCP_COST_LANGFUSE_PUBLIC_KEY=target["public_key"],
                       MCP_COST_LANGFUSE_SECRET_KEY=target["secret_key"])
            if args.agent == HALO:
                env.update(mcp_cost.halo_env(target))
        print(f"Langfuse PR {args.langfuse_pr}: {target['base_url']}")
    # harbor next to this Python (an unactivated venv), else from PATH.
    local = Path(sys.executable).parent / "harbor"
    harbor = str(local) if local.exists() else "harbor"
    cmd = [harbor, "run", "-c", str(cfg_path), "--plugin", "agent_testing_langfuse:AgentTestingLangfusePlugin", "-y"]
    print(f"job {job_name}: config {cfg_path.relative_to(ROOT)}")
    print(" ".join(cmd))
    if args.dry_run:
        return 0
    rc = subprocess.call(cmd, env=env, cwd=ROOT, stdin=subprocess.DEVNULL)
    if skill and (ROOT / "jobs" / job_name).is_dir():
        (ROOT / "jobs" / job_name / "skill.json").write_text(json.dumps(skill.info, indent=2))
    print(f"\nsummary: python scripts/summarize.py jobs/{job_name}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
