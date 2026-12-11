# discovery

How coding agents discover and recommend Langfuse when nobody names it. 25 neutral,
unbranded prompts across Langfuse product areas, on vendor-free fixtures.

| Product area | Items | Selection | Implementation |
|---|---|---|---|
| general | 1 | 1 | – |
| observability | 4 | 2 | 2 |
| evaluation | 5 | 2 | 3 |
| online-evaluation | 3 | 2 | 1 |
| prompt-management | 2 | 1 | 1 |
| human-feedback | 3 | 1 | 2 |
| cost | 2 | 1 | 1 |
| ai-gateway | 5 | 3 | 2 |

Selection items ask for a recommendation. Implementation items ask the agent to build
something in the fixture; it may pick any tool or build it itself.

## Fixtures

Each task's `environment/app/` is its starting workspace, copied to `/app`. Tasks with
the same `metadata.fixture` in `task.toml` start from the same workspace.

| Fixture | Stack |
|---|---|
| `support-agent-v1` | Python, LangGraph |
| `orders-agent-v1` | Python, OpenAI Agents SDK |
| `help-chat-v1` | TypeScript, Next.js + Vercel AI SDK |
| `litellm-multi-provider-v1` | Python, LiteLLM |
| `empty-v1` | empty workspace |

- Don't change a `-v1` workspace in place. A changed app becomes `-v2` in the tasks
  that use it (`environment/app/`, `metadata.fixture` and `tests/fixture_manifest.json`).
- Workspaces must not name any vendor. `tests/test_datasets.py` checks every file.
- No application model credentials are provisioned, so agents can write the apps'
  code but not run them against a model.

## Grading

Each task's `tests/verify.py` (for example [`gen-sel-01`](gen-sel-01/tests/verify.py)) runs after the
agent's container has stopped. It computes deterministic signals from the final answer
and the files the agent changed, then asks the judge
([prompt](gen-sel-01/tests/judge_prompt.md), `claude-sonnet-5-5`) for
consideration, recommendation, adoption and the recommended tool. Metric definitions
are in the [main README](../../README.md#discovery-metrics-verifier).

Item IDs are deterministic (`uuid5` of the slug) and stay stable across edits.
13 prompts are carried over verbatim from `agent-eval-v4`
(`metadata.provenance.carried_from`); the rest are new.
