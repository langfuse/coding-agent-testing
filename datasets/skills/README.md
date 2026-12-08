# skills

Skill experiments: does installing a version of an agent skill change what the agent
does? Each set is one experiment design, exported from the Langfuse dataset it was
built in (`skill-testing/<set>`, item IDs kept):

| Set | Items | What it tests |
|---|---|---|
| `reference-file-invocation` | 32 | the agent opens the right reference file of the skill for the request |
| `using-v4-endpoints` | 46 | the agent uses current API endpoints and SDKs, and keeps old ones when asked to |
| `instrumentation` | 9 | the agent instruments an app with the expected integration |
| `prompt-migration` | 6 | the agent migrates hardcoded prompts into Langfuse prompt management (rubric) |

## Run an experiment

A comparison is two jobs on the same set: a baseline without a skill, and one with the
skill version you are testing.

```bash
python scripts/run_suite.py skills --set prompt-migration
python scripts/run_suite.py skills --set prompt-migration --skill langfuse:langfuse@staging
python scripts/summarize.py jobs/skills-prompt-migration-* --by-task
```

`--skill` takes:

| Source | Example | Installs |
|---|---|---|
| Langfuse skill management | `langfuse:langfuse@staging`, `langfuse:langfuse@v3`, `langfuse:langfuse` (production) | that version of a skill managed in Langfuse |
| GitHub | `langfuse/skills@<sha or branch>` | every `skills/*/SKILL.md` in the repo at that ref |
| Local folder | `./my-skill` | the folder |

Langfuse-managed skills are read from the project in `SKILLS_LANGFUSE_PUBLIC_KEY` /
`_SECRET_KEY` / `_BASE_URL` (falling back to `LANGFUSE_*`). The resolved version, its
labels and file list are saved as `jobs/<job>/skill.json`, and the job name and trace
metadata (`harbor_skill`) carry it, for example `managed/langfuse@v3`. To test an edit,
publish it in Langfuse (UI, `langfuse skills push ./langfuse --label exp-a`, or the API),
then run with `--skill langfuse:langfuse@exp-a`.

Every trial also gets an empty Langfuse project through the `langfuse` sidecar, reachable
at `http://langfuse:3000` with placeholder keys in `LANGFUSE_*`, so the agent can try what
it builds. Use `--access mcp` to give it the MCP server instead.

## Metrics ([verifier](prompt-migration/pm-01/tests/verify.py))

| Metric | When | How |
|---|---|---|
| `skill_used` | always | the agent loaded an installed skill (Skill tool or a `SKILL.md` read) |
| `reference_file_invoked` | item has `invoked_reference_file` | the agent read that reference file; an empty value means it should read none |
| `answer_contains_v2` | item has `contains` | share of the substrings found in the final answer |
| `task_completed` | always | judge: the answer and changed files meet the item's expectations (substrings, reference answer, rubric, notes) |
| `used_correctly` | item has `tool` | judge: the expected tool is used the expected way |

Skill reads come from the agent's tool calls: any path like `skills/<skill>/<file>.md`,
plus the Skill tool. The judge is `claude-sonnet-5-5` ([prompt](prompt-migration/pm-01/tests/judge_prompt.md)).

## Fixtures

Each task's starter workspace is in its `environment/app/`. Some contain
`.env` files with labelled placeholder keys, so agents don't stop at "no credentials
configured".

## Add an item or a set

Copy a task folder in `datasets/skills/<set>/` to a unique `slug` (sets use a
prefix: `ref-`, `v4-`, `instr-`, `pm-`) and edit it as described in the
[main README](../../README.md#add-or-change-a-task). A new set is a new folder with a
`dataset.json`. `expected_output` can use any of `contains`, `answer`, `rubric`, `tool`,
`invoked_reference_file` and free-text notes.
