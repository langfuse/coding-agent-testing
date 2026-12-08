# Brightcart order assistant

Handles order requests from the Brightcart help widget: order status, cancellations, address changes and refunds. Built with the OpenAI Agents SDK. The **Order desk** agent handles orders and hands refund, damaged-item and missing-item requests to the **Refunds** agent.

## Setup

Python 3.11+.

```sh
pip install -r requirements.txt
export LLM_BASE_URL=...   # OpenAI-compatible endpoint
export LLM_API_KEY=...
export LLM_MODEL=gpt-4.1  # production model (default)
python -m brightcart.cli --customer CU-2013 "Where is my order BC-70475?"
pytest
```

From code (this is what the web backend calls):

```python
from brightcart.handler import handle

result = handle("Can I still cancel BC-70475?", customer_id="CU-2013")
result["reply"]     # message shown to the customer
result["events"]    # every tool call with arguments and result
result["refunds"]   # refunds created during the request
```

## Layout

| Path | What it is |
|---|---|
| `brightcart/assistants.py` | Agent definitions, instructions and handoff |
| `brightcart/tools.py` | Tools: list/lookup orders, cancel, change address, refunds |
| `brightcart/store.py` | Order data plus a simulator of the side effects of each action (no real payments) |
| `brightcart/handler.py` | Runs one request and returns reply, events and refunds |
| `data/orders.json` | Orders for 40 test customers |
| `data/golden.jsonl` | 120 requests reviewed by the ops team, with the expected tool calls, tools that must not be called, and the expected outcome |
| `tests/` | Existing tests |

Card refunds are confirmed by the payment processor asynchronously, so `issue_refund` returns `status: pending` for card payments.
