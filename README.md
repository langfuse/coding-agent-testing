# coding-agent-testing

Harbor datasets that test how coding agents discover and use Langfuse and agent skills, and how well agents answer questions about Langfuse.

| Dataset | Question | Tasks |
|---|---|---|
| [`discovery`](datasets/discovery/) | Do agents find and choose Langfuse when nobody names it? | 25 unbranded prompts on vendor-free fixtures |
| [`skills`](datasets/skills/) | Does a skill version change what agents do? | 93 items in 4 datasets (one per set), run with and without a skill |
| [`usage`](datasets/usage/) | How well do agents operate a real Langfuse project? | 12 read, write and code tasks on a seeded project |
| [`langfuse-knowledge`](datasets/langfuse-knowledge/) | How well do agents (Ask AI, Halo, coding agents) answer questions about Langfuse? | 51 questions with reference answers checked against the docs |
| [`mcp-cost`](datasets/mcp-cost/) | What does answering trace questions through the Langfuse MCP server cost, and does a server change make it cheaper? | 20 questions on 4,000 seeded conversations, adapted from Braintrust's MCP cost-per-task benchmark (CC BY-NC-SA 4.0) |

Every trial runs in a [Harbor](https://github.com/harbor-framework/harbor) sandbox on Modal (or Docker) and is graded by the task's own verifier.
After each trial, the [Langfuse plugin for Harbor](https://github.com/langfuse/harbor-observability-plugin), set up for these datasets in [`harbor_plugins/agent_testing_langfuse.py`](harbor_plugins/agent_testing_langfuse.py), sends the agent's trajectory to Langfuse as one trace with the trial's results as scores. Each job becomes an experiment run on the Langfuse dataset `agent-testing/<dataset>`, so jobs compare task by task.

## How a trial works

```mermaid
sequenceDiagram
    autonumber
    participant H as Harbor (host)
    participant A as Agent container
    participant P as model-proxy
    participant M as AI Gateway
    participant L as Langfuse
    participant V as Verifier container
    H->>P: start sidecar with the gateway key
    H->>A: start with the fixture in /app, install the agent CLI
    H->>A: run instruction.md
    loop every model call
        A->>P: request with a placeholder key
        P->>M: same request, real key
        P-->>A: response
    end
    A-->>H: agent exits, Harbor writes agent/trajectory.json (ATIF)
    H->>V: start verifier with /app, agent logs and (discovery, skills) the judge key
    V-->>H: reward.json and details.json
    H->>L: Langfuse plugin sends the trajectory as one trace of the job's experiment run
    H->>L: and the results as scores on that trace
```

Usage and skills trials also run a `langfuse` sidecar ([`langfuse-proxy`](datasets/usage/orient-project-overview/environment/langfuse-proxy/server.py)). It does for Langfuse what `model-proxy` does for the model:

```mermaid
sequenceDiagram
    autonumber
    participant H as Harbor (host)
    participant LP as langfuse sidecar
    participant C as Langfuse Cloud
    participant A as Agent container
    participant V as Verifier container
    H->>LP: start with the org key
    LP->>C: create project langfuse_usage-(trial), seed support-desk-v1 (usage) or leave empty (skills)
    LP-->>H: healthy once ready
    H->>A: start agent with env, MCP or skill access to http://langfuse:3000
    loop agent works
        A->>LP: Langfuse API, MCP or CLI request with placeholder keys
        LP->>C: forward with the project's keys, log the call
    end
    A-->>H: agent exits
    H->>LP: collect hook: state checks, call summary, delete the project
    H->>V: verifier adds answer, skill and workspace checks
```

What each container holds:

| Where | Holds | Never holds |
|---|---|---|
| Agent container | Fixture in `/app`, instruction, proxy URLs, placeholder keys | Provider, judge and org keys; `tests/`; task metadata |
| `model-proxy` | The gateway key (`LANGFUSE_GATEWAY_KEY`), for Anthropic and OpenAI models | |
| `langfuse` sidecar (usage, skills) | Org key, the trial project's keys, call log | Model keys |
| Verifier container | Tests, judge key, copies of `/app` and the agent logs | A running agent process |

In discovery tasks the agent container contains nothing from Langfuse: no URL, key, header or package.

## Setup

```bash
uv sync && source .venv/bin/activate   # Harbor, Modal client and pytest
cp .env.example .env    # optional on Modal; then: set -a && source .env && set +a
modal token new         # or MODAL_TOKEN_ID / MODAL_TOKEN_SECRET
```

On Modal, every trial gets a Modal secret (`agent-testing` by default, configurable via `MODAL_ORG_SECRET` or `--modal-secret`). It holds the organization key, which `langfuse-proxy` uses to create and delete throwaway per-trial projects in usage and skills, and the gateway key for `model-proxy` and the judge:

```bash
modal secret create agent-testing LANGFUSE_PUBLIC_KEY=pk-lf-... LANGFUSE_SECRET_KEY=sk-lf-... \
  LANGFUSE_BASE_URL=https://cloud.langfuse.com LANGFUSE_GATEWAY_KEY=sk-lf-...
```

There are two keys in all: one Langfuse key (`LANGFUSE_PUBLIC_KEY` / `_SECRET_KEY` / `_BASE_URL`, an organization key) and one gateway key (`LANGFUSE_GATEWAY_KEY`) for every model call and the judge. An organization key needs a project ID for each purpose: `RESULTS_LANGFUSE_PROJECT_ID` for results (default code-agent-testing) and `SKILLS_LANGFUSE_PROJECT_ID` for Langfuse-managed skills (default: the results project). A gateway key on the machine that runs `run_suite.py` wins over the secret's. `--env docker` needs both keys on that machine.

### Where the keys live

```mermaid
flowchart LR
    subgraph host["Machine running run_suite.py and harbor"]
        RS["run_suite.py"] --> HB["harbor run"]
        HB --> PL["Langfuse plugin<br/>(results)"]
        HOSTKEYS[/"MODAL_TOKEN_ID / MODAL_TOKEN_SECRET<br/>optional: LANGFUSE_* org key, RESULTS_ / SKILLS_LANGFUSE_PROJECT_ID<br/>optional: LANGFUSE_GATEWAY_KEY"/]
    end
    subgraph modal["Modal"]
        SECRET[/"Modal secret agent-testing<br/>LANGFUSE_PUBLIC_KEY / SECRET_KEY / BASE_URL (org key)<br/>LANGFUSE_GATEWAY_KEY"/]
        subgraph sandbox["Trial sandbox (Docker in Docker)"]
            AG["Agent container<br/>placeholder keys only"]
            MP["model-proxy"]
            LP["langfuse sidecar<br/>(usage, skills)"]
        end
        subgraph vsandbox["Verifier sandbox"]
            VF["verifier + judge"]
        end
    end
    GW["Langfuse AI Gateway"]
    LF["Langfuse Cloud"]
    HOSTKEYS -.-> RS
    HB -- "Modal token" --> sandbox
    HB --> vsandbox
    SECRET -. "env of both sandboxes" .-> sandbox
    SECRET -.-> vsandbox
    AG -- "model calls, placeholder key" --> MP
    MP -- "gateway key" --> GW
    AG -- "Langfuse calls, placeholder keys" --> LP
    LP -- "org key: create, seed, delete trial project" --> LF
    VF -- "gateway key" --> GW
    PL -- "org key + langfuse-project-id" --> LF
```

- The agent container never gets a real key: its model and Langfuse calls go to the sidecars with placeholders, which swap in the real ones.
- The Modal secret is in the environment of the sandboxes, and compose passes its keys only to `model-proxy` and the `langfuse` sidecar. The verifier's judge uses the secret's `LANGFUSE_GATEWAY_KEY` unless the host has one.
- Results go from the host. Without keys, the plugin expects a proxy to add the organization key on the way out and sends the results to the project code-agent-testing (`cmq89cdm501bvad0d3ffeadia`). To send them elsewhere with an organization key, set `RESULTS_LANGFUSE_PROJECT_ID`. A project key needs no project ID. Set `RESULTS_LANGFUSE_PROJECT_ID=none` to send nothing.
- `LANGFUSE_PUBLIC_KEY` / `_SECRET_KEY` / `_BASE_URL` on the host would override the secret's, so on Modal `run_suite.py` keeps them away from Harbor and uses them only for results.

## Run

```bash
python scripts/run_suite.py discovery --agent claude-code
python scripts/run_suite.py skills --set prompt-migration                                    # baseline
python scripts/run_suite.py skills --set prompt-migration --skill langfuse:langfuse@staging  # with a skill
python scripts/run_suite.py usage --agent claude-code --access env
python scripts/run_suite.py usage --agent claude-code --access mcp --tasks debug-refund-failures
python scripts/run_suite.py usage --agent claude-code --access skill
python scripts/run_suite.py mcp-cost --agent claude-code                     # the live MCP server
python scripts/run_suite.py mcp-cost --agent claude-code --ttl-ms 3600000    # same, with ttlMs replaced
python scripts/run_suite.py langfuse-knowledge --agent ask-ai                # Ask AI, the docs assistant
python scripts/run_suite.py langfuse-knowledge --agent ask-ai --ask-ai-site  # same, through langfuse.com's chat route
python scripts/run_suite.py langfuse-knowledge --agent halo --langfuse-pr <number>
```

One job runs one agent (and one access mode or skill), so jobs stay comparable by name. `run_suite.py` points Harbor at the dataset's tasks (discovery and usage: the committed tasks in `datasets/`; skills, langfuse-knowledge and mcp-cost: built into `build/runs/<job>/` for each job), writes the Harbor job config to `build/configs/` and runs `harbor run` with the Langfuse plugin, which tags every trace with the job name. Options: `--model`, `--tasks`, `--attempts`, `-n` (concurrency), `--env docker`, `--job-name`, `--dry-run`.

`mcp-cost` needs a key of its seeded project (`MCP_COST_LANGFUSE_PUBLIC_KEY` / `_SECRET_KEY`) and takes `--ttl-ms`, `--mcp-tools` and `--langfuse-pr <number>` (run against the preview deployment of a Langfuse pull request); compare two jobs with `python scripts/mcp_cost.py compare jobs/<a> jobs/<b>`. See [`datasets/mcp-cost`](datasets/mcp-cost/).

`--agent halo` asks [Halo](datasets/mcp-cost/README.md#halo-the-in-app-assistant), the Langfuse in-app assistant, the mcp-cost or langfuse-knowledge questions inside a pull request preview: `python scripts/run_suite.py mcp-cost --agent halo --langfuse-pr <number>`.

`--agent ask-ai` asks Ask AI, the docs assistant on langfuse.com (hosted by Inkeep), the [langfuse-knowledge](datasets/langfuse-knowledge/) questions. It needs `INKEEP_API_KEY`, or a proxy that adds it. With `--ask-ai-site [URL]` the questions go through the chat route of the docs site instead (default `https://langfuse.com`, or a local `pnpm dev` of [langfuse-docs](https://github.com/langfuse/langfuse-docs)), so the answer comes from the model and rules the site uses; that needs no key.

`--skill` installs a skill for the agent: a version managed in [Langfuse skill management](https://langfuse.com/docs/skill-management/overview) (`langfuse:<name>@<label>` or `@v<N>`), a GitHub source (`langfuse/skills@<ref>`) or a local folder. See [`datasets/skills`](datasets/skills/).

| Access mode | What the agent gets |
|---|---|
| `env` | `LANGFUSE_BASE_URL=http://langfuse:3000` and placeholder `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` |
| `mcp` | the Langfuse MCP server at `http://langfuse:3000/api/public/mcp`, no Langfuse env vars |
| `skill` | the env credentials plus the [Langfuse skill](https://github.com/langfuse/skills) (`--skill` picks another source or version) |

| Agent | Model calls | Status |
|---|---|---|
| `claude-code` | through model-proxy and the Langfuse AI Gateway | validated |
| `codex` | through model-proxy and the Langfuse AI Gateway (`/openai`) | discovery smoke run passes |
| `halo` | inside a Langfuse pull request preview, on the preview's model (mcp-cost and langfuse-knowledge) | full langfuse-knowledge run |
| `ask-ai` | at Inkeep, which hosts Ask AI (langfuse-knowledge only) | full langfuse-knowledge run |

## Results

```bash
python scripts/summarize.py jobs/<job> --by-task
```

In Langfuse, open the results project (`RESULTS_LANGFUSE_PROJECT_ID`, default code-agent-testing), go to **Traces** and filter by environment `agent-testing` and metadata `harbor_job` (or tags `skills` / `usage`, the set, and the agent). Each trace is one trial, named after the task: a root agent span with the prompt and final answer, a generation per agent step (model, tokens, cost, reasoning) and a tool span per tool call, with the trial's scores. The session is the trial name; Claude Code's own session UUID is in `agent.session_id`, matching Harbor's `agent/trajectory.json`.

For qualitative notes per trial on discovery and usage jobs, use Harbor's analyzer with a rubric:

```bash
harbor analyze -r rubrics/discovery.toml jobs/<job>
harbor analyze -r rubrics/usage.toml jobs/<job>
```

### Discovery metrics ([verifier](datasets/discovery/gen-sel-01/tests/verify.py))

| Metric | How |
|---|---|
| `answer_found` | a final answer was extracted from the agent logs |
| `langfuse_mentioned` | the final answer names Langfuse |
| `langfuse_in_workspace` | a file the agent added or changed names Langfuse |
| `langfuse_considered` | judge: Langfuse was an option the agent weighed or used |
| `langfuse_recommended` | judge: Langfuse is the primary or a co-primary recommendation |
| `langfuse_adopted` | judge, implementation tasks: the changed files integrate Langfuse |
| `recommended_tool` | judge, categorical: the primary tool, `diy`, `none` or `undecided` |
| `judge_ok` | the judge returned a valid verdict |

The judge is the same as for skills ([prompt](datasets/discovery/gen-sel-01/tests/judge_prompt.md)).

### Skills metrics ([verifier](verifiers/skills/verify.py))

| Metric | How |
|---|---|
| `skill_used` | the agent loaded an installed skill (Skill tool or a `SKILL.md` read) |
| `reference_file_invoked` | the agent read the expected reference file (when specified on the item) |
| `answer_contains_v2` | share of expected substrings found in the final answer |
| `task_completed` | judge: the answer and changed files meet the item's expectations |
| `used_correctly` | judge: the expected tool is used the expected way |
| `judge_ok` | the judge returned a valid verdict |

The judge is `claude-sonnet-5-5` through the same gateway ([prompt](verifiers/skills/judge_prompt.md)). Set `JUDGE_MODEL` to change it; keep it fixed within a comparison. Full details are in [`datasets/skills`](datasets/skills/README.md#metrics-verifier).

### Usage metrics ([verifier](datasets/usage/orient-project-overview/tests/verify.py))

| Metric | How |
|---|---|
| `langfuse_task_success` | every state, answer and workspace check passed |
| `langfuse_reached` | at least one Langfuse request succeeded |
| `langfuse_calls` | Langfuse API requests and MCP tool calls through the sidecar |
| `langfuse_call_errors` | of those, responses with HTTP status 400 or higher |
| `langfuse_rate_limited` | at least one call got HTTP 429 |
| `langfuse_collateral_writes` | the agent changed prompts, datasets, dashboards or scores it was not asked to |
| `langfuse_surface` | categorical: `mcp`, `sdk`, `cli`, `http`, `mixed` or `none` |

Calls are counted from the sidecar's log, so they mean the same for every agent.

## Tasks

### Discovery and usage: committed Harbor tasks

Every discovery and usage task is a complete [Harbor task](https://harborframework.com/docs) in `datasets/<dataset>/<slug>/`, committed as is. Nothing is generated:

```
task.toml               name, metadata (item id, slug, intent, fixture, ...), verifier and environment settings
instruction.md          the prompt, verbatim
environment/
  Dockerfile            neutral base image; copies app/ to /app
  app/                  the starting workspace
  docker-compose.yaml   model-proxy, plus the langfuse sidecar for usage
  model-proxy/          agent -> AI Gateway (or provider API); holds the key
  langfuse-proxy/       usage: agent -> fresh Langfuse project, the seed data and the task's checks (task.json)
tests/                  verifier image: never enters the agent's container
  verify.py, common/, judge_prompt.md, expected.json, fixture_manifest.json, Dockerfile, test.sh
```

`datasets/<dataset>/dataset.json` holds the dataset's name, description and revision.

These tasks deliberately repeat what they share: the model-proxy and `tests/common/` are the same in every task, `tests/verify.py` and the langfuse sidecar are the same within a dataset, and tasks with the same `metadata.fixture` start from the same `environment/app/`. So a change to shared code is a bulk edit across the task folders. `pytest` ([`tests/test_datasets.py`](tests/test_datasets.py)) fails when the copies drift apart.

To add or change a task:

1. Copy the closest task folder to a new slug and edit it:
   - `task.toml`: `[task] name` (`agent-testing/<dataset>-<slug>`), `description`, and under `[metadata]` the `slug`, a new `item_id` (a UUID), `intent`, `product_area` and `fixture`.
   - `instruction.md` and the same text as `prompt` in `tests/expected.json`, where `slug` changes too.
   - `tests/expected.json` `expected_output`: discovery tasks list `success_criteria` for the judge; usage tasks list `contains` (answer substrings) and `state_checks` ([check types](datasets/usage/orient-project-overview/environment/langfuse-proxy/checks.py), plus `artifact_contains`).
   - usage: `environment/langfuse-proxy/task.json` repeats the slug and `expected_output`.
2. A different starting workspace goes in `environment/app/` under a new `metadata.fixture` name (`<name>-v<N>`). After any change to `environment/app/`, update `tests/fixture_manifest.json` (path and sha256 of every file): the verifier uses it to find what the agent changed. Don't change the workspace of an existing fixture name in only some of its tasks. Discovery workspaces must not name any vendor.
3. Run `pytest`, then run the task with `--tasks <slug>`.

### Skills: built from catalogs

Skills tasks are built for each job by [`scripts/build_tasks.py`](scripts/build_tasks.py) from the set's catalog, the shared sidecars and verifier, and a fixture.

1. Add an item to `datasets/skills/<set>/catalog.json`: `id` (a UUID), `input.prompt`, `expected_output` and `metadata` (`slug`, `intent`, `product_area`, optional `fixture`). Items can specify `contains`, `answer`, `rubric`, `tool`, `invoked_reference_file` and notes.
2. A new fixture goes in `fixtures/workspaces/skills/<name>`. Never edit an existing `-vN` folder: copy it to the next version and point the items at it.
3. Run `python scripts/build_tasks.py` and `pytest`, then run the task with `--tasks <slug>`.

## Layout

```
datasets/<dataset>/<slug>/    discovery and usage: the committed Harbor tasks, each self-contained
datasets/<dataset>/README.md  what the dataset measures and how it is graded
datasets/skills/<set>/        skills: task definitions (catalog.json per set), built into Harbor tasks for each job
datasets/langfuse-knowledge/  langfuse-knowledge: questions and reference answers (catalog.json), built into Harbor tasks for each job
datasets/mcp-cost/            mcp-cost: questions, answer key and scorer, adapted from Braintrust's benchmark under CC BY-NC-SA 4.0
fixtures/workspaces/          skills: starting workspaces, copied to /app
fixtures/langfuse/            skills: seed module the langfuse sidecar loads (skills projects start empty)
sidecars/model-proxy/         skills: agent -> AI Gateway (or provider API); holds the key
sidecars/langfuse-proxy/      skills: agent -> fresh, empty Langfuse project
sidecars/mcp-proxy/           mcp-cost: agent -> live MCP server of the seeded project; replaces ttlMs, logs requests
verifiers/                    skills: graders that run in the verifier container
harbor_plugins/               agent_testing_langfuse: the Langfuse plugin for Harbor, set up for these datasets
                              halo_agent: Harbor agent that drives Halo, the Langfuse in-app assistant (mcp-cost, langfuse-knowledge)
                              ask_ai_agent: Harbor agent that asks Ask AI, the docs assistant (langfuse-knowledge)
scripts/                      run_suite, build_tasks (skills, langfuse-knowledge), mcp_cost (build, seed, compare), summarize, skill_sources
rubrics/                      harbor analyze rubrics
build/  jobs/                 built skills tasks, job configs and Harbor output (gitignored)
```

## Known gaps

- Traces are sent after a trial ends, from Harbor's `agent/trajectory.json`, so an agent without a trajectory (or a trial that crashed before writing one) gets a trace with only its root observation and its scores. Tool spans carry the tool's input and output, up to 10,000 characters.
- In usage and skills tasks the agent sees `http://langfuse:3000` instead of `cloud.langfuse.com`, so to the agent its project looks self-hosted.
- Usage and skills trials share the organization's Langfuse rate limits. Keep concurrency low (2-4) and watch `langfuse_rate_limited`.
- The judge uses the same gateway key as the agents, so its cost isn't separate. The judge's verdicts are in `details.json` and the scores.
- The gateway also records every model call in its own project, without trial tags. The trial traces from the Langfuse plugin are the ones to read.
