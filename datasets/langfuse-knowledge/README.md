# langfuse-knowledge

Langfuse Knowledge: how well does an agent answer questions about Langfuse? 51 questions,
each with a reference answer checked against the Langfuse docs. It is meant for Ask AI (the
docs assistant on langfuse.com), Halo (the in-app assistant) and coding agents.

`catalog.json` holds the items; `run_suite.py` builds the Harbor tasks from it for each job.

```bash
python scripts/run_suite.py langfuse-knowledge --agent ask-ai
python scripts/run_suite.py langfuse-knowledge --agent halo --langfuse-pr <number>
python scripts/run_suite.py langfuse-knowledge --agent claude-code
python scripts/summarize.py jobs/langfuse-knowledge-* --by-task
```

## Items

The questions come from real demand: questions users asked Ask AI, support tickets and GitHub
Discussions, plus questions written from the changelog and synthetic ones for cases real
demand does not cover. They were clustered, anonymised (no customer names, companies, emails
or project IDs) and reviewed one by one. Every question names Langfuse, so it stands on its
own outside the Langfuse docs or app.

| Product area | Items | | Product area | Items |
|---|---|---|---|---|
| tracing | 6 | | prompts | 2 |
| evaluation | 6 | | datasets | 2 |
| billing | 5 | | data-management | 2 |
| self-hosting | 5 | | agent-tooling | 2 |
| sdk | 4 | | access-control | 2 |
| api | 4 | | data-platform | 2 |
| gateway | 4 | | topics, dashboards, security, alerts, cost-tracking | 1 each |

| Question type (`intent`) | Items | | Difficulty | Items | | `special` | Items |
|---|---|---|---|---|---|---|---|
| conceptual | 19 | | easy | 12 | | multi-hop (needs two or more docs pages) | 9 |
| how-to | 12 | | medium | 17 | | false-premise (the feature asked about does not exist) | 7 |
| troubleshooting | 10 | | hard | 22 | | deprecated (asks about a removed API or SDK surface) | 7 |
| does-langfuse-support | 10 | | | | | freshness (changed recently) | 3 |

Each item:

| Field | Content |
|---|---|
| `input.prompt` | the question, sent to the agent verbatim |
| `expected_output.reference_answer` | the answer, checked against the docs on `metadata.docs_checked` |
| `expected_output.must_mention` | facts a correct answer states |
| `expected_output.must_not_say` | statements a correct answer does not make (common wrong answers) |
| `expected_output.docs_urls` | the docs pages the reference answer rests on |
| `metadata` | `slug`, `product_area`, `intent`, `difficulty`, `special`, `source`, `answer_status` |

`answer_status` is `verified` (41 items, the docs state the answer) or `needs-check` (10 items,
mostly "this is not supported" answers that rest on a support reply and not on a docs page).
Read results on `needs-check` items with that in mind.

Slugs (`lk-NNN`) and item IDs (`uuid5` of the slug) stay stable. Add new items with new
slugs; when the docs change, update the reference answer and `docs_checked`, and raise
`catalog_revision` when results are no longer comparable.

## Agents

| Agent | How it is asked |
|---|---|
| `ask-ai` | one user message to Ask AI's OpenAI-compatible API at Inkeep ([`ask_ai_agent.py`](../../harbor_plugins/ask_ai_agent.py)); needs `INKEEP_API_KEY` |
| `ask-ai --ask-ai-site [URL]` | one user message to the docs site's chat route (`/api/chat`, default `https://langfuse.com`), which picks the model and adds the site's answer rules. No page context is sent |
| `halo` | one message to Halo in the demo project of a Langfuse pull request preview ([`halo_agent.py`](../../harbor_plugins/halo_agent.py)), on the preview's model; a preview of `main` gives Halo as it is on `main` |
| `claude-code`, `codex` | the question as the task instruction, in an empty workspace with web access |

Ask AI and Halo run outside the sandbox, from the machine that runs Harbor; the sandbox only
carries their answer to the verifier.

## Grading

[`verify.py`](../../verifiers/langfuse-knowledge/verify.py) takes the agent's final answer and
asks the judge ([prompt](../../verifiers/langfuse-knowledge/judge_prompt.md), `claude-sonnet-5-5`)
to grade it against the reference answer, the must-mention facts and the must-not-say statements.

| Metric | Meaning |
|---|---|
| `correct` | the verdict is `correct`: right on the main point, must-mention facts covered, no must-not-say statement |
| `answer_score` | 1 correct, 0.5 partially correct, 0 incorrect |
| `must_mention_coverage` | share of the must-mention facts the answer covers |
| `must_not_say_violations` | must-not-say statements the answer makes |
| `contradiction` | the answer makes a must-not-say statement or otherwise contradicts the reference |
| `abstained` | the answer does not answer: it does not know, asks back or only points elsewhere |
| `answer_found`, `judge_ok` | a final answer was found; the judge returned a usable verdict |
| `verdict` (categorical) | `correct`, `partially_correct`, `incorrect`, `no_answer` |

An answer that goes along with a false premise is incorrect; one that only abstains is
incorrect too. The judge's reasoning is the comment on the scores and in `details.json`.
