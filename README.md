# coding-agent-testing

Harbor suites that test how coding agents discover and use Langfuse and agent skills.

| Suite | Question | Tasks |
|---|---|---|
| [`discovery`](suites/discovery/) | Do agents find and choose Langfuse when nobody names it? | 25 unbranded prompts on vendor-free fixtures |
| [`skills`](suites/skills/) | Does a skill version change what agents do? | 93 items in 4 sets, run with and without a skill |
| [`usage`](suites/usage/) | How well do agents operate a real Langfuse project? | 12 read, write and code tasks on a seeded project |

Every trial runs in a [Harbor](https://github.com/harbor-framework/harbor) sandbox on Modal (or Docker) and is graded by the task's own verifier.
After each trial, the [Langfuse plugin for Harbor](https://github.com/langfuse/harbor-observability-plugin), set up for these suites in [`harbor_plugins/agent_testing_langfuse.py`](harbor_plugins/agent_testing_langfuse.py), sends the agent's trajectory to Langfuse as one trace with the trial's results as scores. Each job becomes an experiment run on the dataset `agent-testing/<suite>`, so jobs compare task by task.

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

Usage and skills trials also run a `langfuse` sidecar ([`sidecars/langfuse-proxy`](sidecars/langfuse-proxy/server.py)). It does for Langfuse what `model-proxy` does for the model:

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
| `model-proxy` | Model keys (`LANGFUSE_GATEWAY_KEY`, or `ANTHROPIC_API_KEY`; `OPENAI_API_KEY`) | |
| `langfuse` sidecar (usage, skills) | Org key, the trial project's keys, call log | Model keys |
| Verifier container | Tests, judge key, copies of `/app` and the agent logs | A running agent process |

In discovery tasks the agent container contains nothing from Langfuse: no URL, key, header or package.

## Setup

```bash
uv sync && source .venv/bin/activate   # Harbor, Modal client and pytest
cp .env.example .env    # fill in the keys, then: set -a && source .env && set +a
modal token new         # or MODAL_TOKEN_ID / MODAL_TOKEN_SECRET
```

Usage and skills trials on Modal read the organization key (used by `langfuse-proxy` to create and delete throwaway per-trial projects) from a Modal secret (`langfuse-org` by default, configurable via `MODAL_ORG_SECRET` or `--modal-secret`):

```bash
modal secret create langfuse-org LANGFUSE_ORG_PUBLIC_KEY=pk-lf-... LANGFUSE_ORG_SECRET_KEY=sk-lf-...
```

## Run

```bash
python scripts/run_suite.py discovery --agent claude-code
python scripts/run_suite.py skills --set prompt-migration                                    # baseline
python scripts/run_suite.py skills --set prompt-migration --skill langfuse:langfuse@staging  # with a skill
python scripts/run_suite.py usage --agent claude-code --access env
python scripts/run_suite.py usage --agent claude-code --access mcp --tasks debug-refund-failures
python scripts/run_suite.py usage --agent claude-code --access skill
```

One job runs one agent (and one access mode or skill), so jobs stay comparable by name. `run_suite.py` builds the tasks into `build/runs/<job>/` (so jobs can run side by side), writes the Harbor job config to `build/configs/` and runs `harbor run` with the Langfuse plugin, which tags every trace with the job name. Options: `--model`, `--tasks`, `--attempts`, `-n` (concurrency), `--env docker`, `--job-name`, `--dry-run`.

`--skill` installs a skill for the agent: a version managed in [Langfuse skill management](https://langfuse.com/docs/skill-management/overview) (`langfuse:<name>@<label>` or `@v<N>`), a GitHub source (`langfuse/skills@<ref>`) or a local folder. See [`suites/skills`](suites/skills/).

| Access mode | What the agent gets |
|---|---|
| `env` | `LANGFUSE_BASE_URL=http://langfuse:3000` and placeholder `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` |
| `mcp` | the Langfuse MCP server at `http://langfuse:3000/api/public/mcp`, no Langfuse env vars |
| `skill` | the env credentials plus the [Langfuse skill](https://github.com/langfuse/skills) (`--skill` picks another source or version) |

| Agent | Model calls | Status |
|---|---|---|
| `claude-code` | through model-proxy and the Langfuse AI Gateway (or the Anthropic API) | validated |
| `codex` | through model-proxy to OpenAI at `/openai/v1` | not yet validated |
| `cursor` | Cursor's own endpoint (`CURSOR_API_KEY`) | not yet validated |

## Results

```bash
python scripts/summarize.py jobs/<job> --by-task
```

In Langfuse, open the results project (`RESULTS_LANGFUSE_*`), go to **Traces** and filter by environment `agent-testing` and metadata `harbor_job` (or tags `skills` / `usage`, the set, and the agent). Each trace is one trial, named after the task: a root agent span with the prompt and final answer, a generation per agent step (model, tokens, cost, reasoning) and a tool span per tool call, with the trial's scores. The session is the trial name; Claude Code's own session UUID is in `agent.session_id`, matching Harbor's `agent/trajectory.json`.

For qualitative notes per trial on discovery and usage jobs, use Harbor's analyzer with a rubric:

```bash
harbor analyze -r rubrics/discovery.toml jobs/<job>
harbor analyze -r rubrics/usage.toml jobs/<job>
```

### Discovery metrics ([verifier](verifiers/discovery/verify.py))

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

The judge is the same as for skills ([prompt](verifiers/discovery/judge_prompt.md)).

### Skills metrics ([verifier](verifiers/skills/verify.py))

| Metric | How |
|---|---|
| `skill_used` | the agent loaded an installed skill (Skill tool or a `SKILL.md` read) |
| `reference_file_invoked` | the agent read the expected reference file (when specified on the item) |
| `answer_contains_v2` | share of expected substrings found in the final answer |
| `task_completed` | judge: the answer and changed files meet the item's expectations |
| `used_correctly` | judge: the expected tool is used the expected way |
| `judge_ok` | the judge returned a valid verdict |

The judge is `claude-sonnet-5-5` through the same gateway ([prompt](verifiers/skills/judge_prompt.md)). Set `JUDGE_MODEL` to change it; keep it fixed within a comparison. Full details are in [`suites/skills`](suites/skills/README.md#metrics-verifier).

### Usage metrics ([verifier](verifiers/usage/verify.py))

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

## Add a task

1. Add an item to `suites/discovery/catalog.json`, `suites/skills/<set>/catalog.json` or `suites/usage/catalog.json`: `id` (a UUID), `input.prompt`, `expected_output` and `metadata` (`slug`, `intent`, `product_area`, optional `fixture`).
   - Discovery items list `success_criteria` for the judge.
   - Skills items can specify `contains`, `answer`, `rubric`, `tool`, `invoked_reference_file` and notes.
   - Usage items list `contains` (answer substrings) and `state_checks` ([check types](sidecars/langfuse-proxy/checks.py), plus `artifact_contains`).
2. A new fixture goes in `fixtures/workspaces/<name>-v<N>` (or `fixtures/workspaces/skills/<name>`). Never edit an existing `-vN` folder: copy it to the next version and point the items at it. Discovery fixtures must not name any vendor; `tests/test_build_tasks.py` checks that.
3. Run `python scripts/build_tasks.py` and `pytest`, then run the task with `--tasks <slug>`.

## Testing a change with your own job config

Teams testing a new MCP feature or skill write one Harbor job config and run it with the wrapper:

```bash
python scripts/run_suite.py usage --config configs/examples/mcp-preview.yaml
```

The example runs three usage tasks with Claude Code and Codex over MCP, three attempts each. Change the agents, models, `mcp_servers`, `skills` or task list; the wrapper adds the Modal environment, the org-key secret and the scores plugin. Harbor requires credentials in MCP headers as `${VAR}`; the wrapper sets `LANGFUSE_MCP_TOKEN` to the placeholder keys.

## Publish to Harbor Hub

The suites can be published to [Harbor Hub](https://hub.harborframework.com) as private, versioned datasets: `<org>/agent-testing-discovery`, `<org>/agent-testing-usage` and one `<org>/agent-testing-skills-<set>` per skills set.

```bash
harbor auth login                                    # GitHub sign-in, once per machine (or set HARBOR_API_KEY)
python scripts/publish_datasets.py --org <harbor-org> --dry-run
python scripts/publish_datasets.py --org <harbor-org> --share <other-org>
```

Each dataset's `dataset.toml` pins every task by content hash and is tagged with the catalog revision; unchanged tasks are not uploaded again. Publishing uploads the task folders themselves (prompt, fixture, sidecars, verifier with expected answers), never keys. Datasets stay private unless you change them with `harbor datasets visibility`.

## Layout

```
suites/<suite>/               task definitions (catalog.json per suite or skills set)
fixtures/workspaces/          starting workspaces, copied to /app (skills/: the skill sets' workspaces)
fixtures/langfuse/            seed data for usage projects (support-desk-v1)
sidecars/model-proxy/         agent -> AI Gateway (or provider API); holds the key
sidecars/langfuse-proxy/      agent -> fresh Langfuse project (usage: seeded; skills: empty)
verifiers/<suite>/            graders that run in the verifier container
harbor_plugins/               agent_testing_langfuse: the Langfuse plugin for Harbor, set up for these suites
scripts/                      build_tasks, run_suite, summarize, skill_sources, publish_datasets
configs/examples/             job configs to copy
rubrics/                      harbor analyze rubrics
build/  jobs/                 generated tasks and Harbor output (gitignored)
```

## Known gaps

- Traces are sent after a trial ends, from Harbor's `agent/trajectory.json`, so an agent without a trajectory (or a trial that crashed before writing one) gets a trace with only its root observation and its scores. Tool spans carry the tool's input and output, up to 10,000 characters.
- In usage and skills tasks the agent sees `http://langfuse:3000` instead of `cloud.langfuse.com`, so to the agent its project looks self-hosted.
- Usage and skills trials share the organization's Langfuse rate limits. Keep concurrency low (2-4) and watch `langfuse_rate_limited`.
- `run_suite.py` defaults to the gateway key for the judge; set `JUDGE_API_KEY` to keep judge cost separate. The judge's verdicts are in `details.json` and the scores.
- The gateway also records every model call in its own project, without trial tags. The trial traces from the Langfuse plugin are the ones to read.
