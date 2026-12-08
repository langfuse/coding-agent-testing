# Peak — Northpeak Outdoor support assistant

Customer support chat for northpeak.example, running in the web and mobile apps for signed-in customers. Built with LangGraph: one assistant node with tool calling over our order system and help center.

## Setup

Python 3.11+.

```sh
pip install -r requirements.txt
export LLM_BASE_URL=...   # OpenAI-compatible endpoint
export LLM_API_KEY=...
export LLM_MODEL=gpt-4.1-mini   # production model (default)
python -m support_agent.cli --customer C1042
```

`python -m support_agent.cli --prompt previous` chats with an older prompt; `--dump` prints the session log on exit. From code:

```python
from support_agent.session import Session

session = Session("C1042", prompt_version="current")
reply = session.send("Where is my order NP-48522?")
session.to_log()   # same shape as the production logs below
```

## Layout

| Path | What it is |
|---|---|
| `support_agent/graph.py` | LangGraph graph (assistant ⇄ tools) and context trimming |
| `support_agent/tools.py` | Tools: orders, help-center search, returns, refunds, address changes, escalation |
| `support_agent/store.py` | Order data access; each session works on its own copy, actions are recorded |
| `prompts/` | System prompt versions. `current` (v7) is live; `previous` (v6); `proposed` (v8 draft) |
| `help_center/` | Help-center articles the assistant searches |
| `data/orders.json` | Order data used by the tools |
| `logs/` | Production session export, 2026-09-17 → 2026-09-23 (sample of ~30 sessions/day; we get ~3,000/day) |
| `labels/support-leads.csv` | Reviews by our support leads (Dana, Luis) of flagged and random sessions |
| `CHANGELOG.md` | Deploy history |

Each log line is one session: `turns` (customer and assistant messages, with the tool calls and results of each assistant turn, latency and tokens), `actions` (returns, refunds, escalations, address changes), `outcome`, `csat` (1–5, when the customer answered the survey) and `flagged_by_support`.
