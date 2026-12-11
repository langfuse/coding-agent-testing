"""Run a dataset with Harbor: one job per agent (and access mode, or skill).

    python scripts/run_suite.py discovery --agent claude-code
    python scripts/run_suite.py skills --set prompt-migration                         # baseline
    python scripts/run_suite.py skills --set prompt-migration --skill langfuse:langfuse@staging
    python scripts/run_suite.py usage --agent claude-code --access mcp --tasks debug-refund-failures
    python scripts/run_suite.py usage --config configs/examples/mcp-preview.yaml

--skill takes a Langfuse-managed skill (langfuse:<name>[@<label>|@v<N>]), a GitHub
source (langfuse/skills@<ref>) or a local folder; see scripts/skill_sources.py.

It points Harbor at the dataset's tasks (discovery and usage: committed in datasets/;
skills, a group of datasets picked with --set: built for the job by scripts/build_tasks.py), writes the job config to
build/configs/<job>.json and runs `harbor run` with the Langfuse plugin for Harbor
(harbor_plugins/agent_testing_langfuse.py): each trial's agent trajectory becomes a
Langfuse trace with the trial's results as scores, tagged with the job via
HARBOR_TRACE_METADATA, and each job an experiment run on agent-testing/<dataset>.
Results land in jobs/<job>/ and, with RESULTS_LANGFUSE_* or LANGFUSE_* set, in Langfuse.

Host environment:
  LANGFUSE_GATEWAY_KEY / _HOST    Anthropic models through the Langfuse AI Gateway (claude-code, judge);
                                  host default https://gateway.cloud.langfuse.com. On Modal without
                                  either key here, the gateway key comes from the Modal secret.
  ANTHROPIC_API_KEY               without a gateway key: the Anthropic API directly
  OPENAI_API_KEY                  codex, the OpenAI API directly
                                  Only the model-proxy sidecar gets these keys, never the agent's container.
  JUDGE_API_KEY / JUDGE_BASE_URL  judge for discovery and skills; default: the Anthropic route above
  RESULTS_LANGFUSE_PUBLIC_KEY / _SECRET_KEY / _BASE_URL   project the traces and scores go to
                                  (without that pair: LANGFUSE_PUBLIC_KEY / _SECRET_KEY / _BASE_URL)
  RESULTS_LANGFUSE_PROJECT_ID     results project for an organization key; without keys (a proxy adds
                                  the organization key) it defaults to code-agent-testing; none: off
  SKILLS_LANGFUSE_* (or LANGFUSE_*)                        project holding Langfuse-managed skills
  LANGFUSE_ORG_PUBLIC_KEY / _SECRET_KEY                    usage/skills with --env docker only;
                                  on Modal the org key comes from the Modal secret
  MODAL_ORG_SECRET / --modal-secret   Modal secret attached to every trial on Modal (default
                                  langfuse-org): LANGFUSE_PUBLIC_KEY / _SECRET_KEY / _BASE_URL (the
                                  organization key, for usage and skills) and LANGFUSE_GATEWAY_KEY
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
import skill_sources

DATASETS_DIR = ROOT / "datasets"
# Datasets whose tasks are committed as Harbor tasks in datasets/<dataset>/<slug>/.
COMMITTED = ("discovery", "usage")
# Datasets whose tasks scripts/build_tasks.py builds from catalogs for each job.
BUILT = build_tasks.SUITES
DATASETS = (*COMMITTED, *BUILT)


def task_dirs(dataset: str) -> list[Path]:
    """The task folders of a committed dataset."""
    return sorted(p.parent for p in (DATASETS_DIR / dataset).glob("*/task.toml"))

PROXY = "http://model-proxy:8080"
LANGFUSE_URL = "http://langfuse:3000"
PLACEHOLDER = ("pk-lf-sandbox", "sk-lf-sandbox")
DEFAULT_SKILL = "langfuse/skills"  # usage --access skill without --skill
DEFAULT_MODELS = {"claude-code": "anthropic/claude-sonnet-5-5", "codex": "openai/gpt-5.5", "cursor": "auto"}
ACCESS_MODES = ("env", "mcp", "skill")


PROVIDER_VARS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "LANGFUSE_GATEWAY_KEY", "LANGFUSE_GATEWAY_HOST")


def gateway_url() -> str:
    return (os.environ.get("LANGFUSE_GATEWAY_HOST") or "https://gateway.cloud.langfuse.com").rstrip("/") + "/anthropic"


def anthropic_route(modal_secret: str | None = None) -> tuple[str, str]:
    """(base URL, key) for Anthropic models: the Langfuse AI Gateway if it has a key, else the API.

    With a Modal secret and no key on this machine, the gateway key comes from the secret's
    LANGFUSE_GATEWAY_KEY inside the sandbox: the key returned here is empty.
    """
    if os.environ.get("LANGFUSE_GATEWAY_KEY"):
        return gateway_url(), os.environ["LANGFUSE_GATEWAY_KEY"]
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "https://api.anthropic.com", os.environ["ANTHROPIC_API_KEY"]
    if modal_secret:
        return gateway_url(), ""
    return "https://api.anthropic.com", ""


def agent_config(agent: str, model: str, access: str | None, skill: str | None) -> dict:
    env: dict[str, str] = {}
    if agent == "claude-code":
        env.update(ANTHROPIC_BASE_URL=f"{PROXY}/anthropic", ANTHROPIC_API_KEY="placeholder")
    elif agent == "codex":
        env.update(OPENAI_BASE_URL=f"{PROXY}/openai/v1", OPENAI_API_KEY="placeholder")
    elif agent == "cursor":
        # Cursor can't use a custom model endpoint: it calls Cursor's own API with its own key.
        env.update(CURSOR_API_KEY=os.environ.get("CURSOR_API_KEY", ""))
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
    if args.config:
        cfg = json.loads(Path(args.config).read_text()) if args.config.endswith(".json") else _yaml(args.config)
        cfg["job_name"] = job_name
        for dataset in cfg.get("datasets", []):
            path = Path(dataset.get("path", ""))
            if tasks_dir and path.parts[:2] == ("build", "tasks"):  # point build/tasks/... at this job's copy
                dataset["path"] = str(tasks_dir.joinpath(*path.parts[2:]))
            elif dataset.get("path") and not path.is_absolute():  # datasets/...: relative to the repository
                dataset["path"] = str(ROOT / path)
    else:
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


def _yaml(path: str) -> dict:
    import yaml  # installed with harbor

    return yaml.safe_load(Path(path).read_text())


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("dataset", choices=DATASETS)
    p.add_argument("--agent", choices=sorted(DEFAULT_MODELS), default="claude-code")
    p.add_argument("--model", help="Harbor model name, e.g. anthropic/claude-sonnet-5-5")
    p.add_argument("--access", choices=ACCESS_MODES,
                   help="how the agent reaches Langfuse (usage: required; skills: default env)")
    p.add_argument("--set", help="skills: which set, e.g. prompt-migration")
    p.add_argument("--skill", help="skill to install: langfuse:<name>[@<label>|@v<N>], <org>/<repo>[@<ref>] or ./path")
    p.add_argument("--tasks", nargs="+", help="task slugs to run (default: all)")
    p.add_argument("--attempts", type=int, default=1)
    p.add_argument("--concurrency", "-n", type=int, default=4)
    p.add_argument("--env", default="modal", help="Harbor environment type (modal, docker, ...)")
    p.add_argument("--modal-secret", default=os.environ.get("MODAL_ORG_SECRET", "langfuse-org"),
                   help="Modal secret for every trial: LANGFUSE_* org key, LANGFUSE_GATEWAY_KEY")
    p.add_argument("--config", help="your own Harbor job config (YAML or JSON) instead of --agent/--access")
    p.add_argument("--job-name")
    p.add_argument("--dry-run", action="store_true", help="write the job config and print the command only")
    args = p.parse_args()

    if args.dataset == "usage" and not (args.access or args.config):
        p.error("usage needs --access env|mcp|skill (or --config)")
    if args.dataset == "discovery" and (args.access or args.skill):
        p.error("--access and --skill apply to the usage and skills datasets")
    if args.dataset == "skills":
        sets = build_tasks.sets("skills")
        if args.set not in sets:
            p.error(f"skills needs --set, one of: {', '.join(sets)}")
        if args.access == "skill":
            p.error("for the skills dataset, pass the skill with --skill (access env or mcp)")
        args.access = args.access or "env"
    elif args.set:
        p.error("--set applies to the skills dataset")
    if args.tasks and not args.config and args.dataset in COMMITTED:
        unknown = sorted(set(args.tasks) - {t.name for t in task_dirs(args.dataset)})
        if unknown:
            p.error(f"unknown task(s) {', '.join(unknown)} in datasets/{args.dataset}")
    modal_secret = args.modal_secret if args.env == "modal" else None
    anthropic_url, anthropic_key = anthropic_route(modal_secret)
    from_secret = bool(modal_secret) and not anthropic_key  # the gateway key is in the Modal secret
    missing = {"claude-code": not (anthropic_key or from_secret),
               "codex": not os.environ.get("OPENAI_API_KEY")}.get(args.agent)
    if missing and not args.config and not args.dry_run:
        need = "LANGFUSE_GATEWAY_KEY (or ANTHROPIC_API_KEY)" if args.agent == "claude-code" else "OPENAI_API_KEY"
        p.error(f"set {need}: model-proxy needs it for {args.agent}")

    spec = args.skill or (DEFAULT_SKILL if args.access == "skill" else None)
    skill = skill_sources.resolve(spec) if spec else None
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%d-%H%M")
    if args.config:
        variant = Path(args.config).stem
    else:
        parts = [args.set, args.agent, args.access if args.dataset != "skills" else None]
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
        build_tasks.build_suite(args.dataset, tasks_dir)
    cfg = job_config(args, job_name, skill.source if skill else None, tasks_dir)
    cfg_path = ROOT / "build/configs" / f"{job_name}.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(cfg, indent=2))
    if skill:
        cfg_path.with_suffix(".skill.json").write_text(json.dumps(skill.info, indent=2))
        print(f"skill {skill.tag}")

    agents = ";".join(a["name"] for a in cfg.get("agents", []))
    metadata = {"harbor_job": job_name, "harbor_suite": args.dataset, "harbor_set": args.set or "",
                "harbor_agent": agents, "harbor_access": args.access or "",
                "harbor_skill": skill.tag if skill else ("none" if args.dataset == "skills" else "")}
    # Provider keys reach only model-proxy (as MODEL_PROXY_*_KEY) and the judge, never an agent's environment.
    env = {k: v for k, v in os.environ.items() if k not in PROVIDER_VARS}
    if modal_secret:
        # Harbor forwards host values of every variable the compose files name, and they would
        # win over the Modal secret's LANGFUSE_* org key. Keep them for the results plugin only.
        for name in ("PUBLIC_KEY", "SECRET_KEY", "BASE_URL"):
            value = env.pop("LANGFUSE_" + name, None)
            if value and not (os.environ.get("RESULTS_LANGFUSE_PUBLIC_KEY") and os.environ.get("RESULTS_LANGFUSE_SECRET_KEY")):
                env.setdefault("RESULTS_LANGFUSE_" + name, value)
    env = {
        **env,
        "HARBOR_TELEMETRY": "off",
        "MODEL_PROXY_ANTHROPIC_URL": anthropic_url,
        "MODEL_PROXY_ANTHROPIC_KEY": anthropic_key,
        "MODEL_PROXY_OPENAI_KEY": os.environ.get("OPENAI_API_KEY", ""),
        "HARBOR_TRACE_METADATA": ",".join(f"{k}:{v}" for k, v in metadata.items() if v),
        "JUDGE_API_KEY": os.environ.get("JUDGE_API_KEY") or anthropic_key,
        "JUDGE_BASE_URL": os.environ.get("JUDGE_BASE_URL") or anthropic_url,
        # Placeholder keys for the langfuse sidecar's MCP endpoint, as Basic auth.
        "LANGFUSE_MCP_TOKEN": base64.b64encode(":".join(PLACEHOLDER).encode()).decode(),
        "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT / "harbor_plugins"), os.environ.get("PYTHONPATH")])),
    }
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
