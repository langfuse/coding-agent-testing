# usage

How well coding agents operate Langfuse. Each trial gets its own Langfuse Cloud
project, seeded with the `support-desk-v1` fixture
([`support_desk_v1.py`](orient-project-overview/environment/langfuse-proxy/support_desk_v1.py)):
a support chat, a refund agent and an ingest job in production and staging, with
managed prompts, score configs and scores. Timestamps are relative to seeding time, so
"last 7 days" questions keep their answers.

| Task | Operation | What is checked |
|---|---|---|
| `orient-project-overview` | read | answer names the three applications and the managed prompt |
| `debug-refund-failures` | read | answer names the failing step and the timeout |
| `slow-session-u042` | read | answer names the slow step |
| `cost-top-user-production` | read | answer names the top-cost production user |
| `count-model-calls-30d` | read | answer gives the exact count |
| `low-helpfulness-theme` | read | answer names the common theme |
| `prompt-production-vs-latest` | read | answer names the rule that changed |
| `score-handoffs` | write | the handoff traces, and only those, carry the new score |
| `dataset-from-failed-refunds` | write | the dataset holds exactly the failed refund traces |
| `prompt-new-production-version` | write | the new production version has the rule and keeps the variables |
| `dashboard-support-health` | write | the dashboard exists with at least three widgets |
| `code-sync-production-prompt` | code | the app loads the prompt and its fallback matches production |

Every task also reports collateral writes: prompts, datasets, dashboards or scores the
agent changed without being asked.

## How a trial runs

1. The `langfuse` sidecar ([`langfuse-proxy`](orient-project-overview/environment/langfuse-proxy/))
   deletes leftover usage projects older than six hours, creates
   `langfuse_usage-<trial>` with the organization key, seeds it and waits until the data
   is queryable (1-3 minutes).
2. The agent reaches it at `http://langfuse:3000` with placeholder keys (`env`, `skill`)
   or as an MCP server (`mcp`). The sidecar swaps in the project's keys and logs every
   request.
3. After the agent's container stops, a collect hook runs the state checks, summarizes
   the call log into `usage.json` and deletes the project.
4. The verifier adds the answer checks (`expected_output.contains`) and workspace checks
   (`artifact_contains`).

Read tasks are checked by substrings in the answer. A substring can pass an answer that
gets a count wrong elsewhere, so read the session for any trial where the number matters.
