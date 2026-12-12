"""mcp-cost verifier: is the answer correct, and what did it cost in MCP traffic?

The answer is scored by the benchmark's own scorer (``tau2_investigation_cases.py``,
copied into the verifier image when the task is built) against the answer key
derived from the public tau2-bench exports. The mcp-proxy sidecar's summary of the
agent's MCP requests (``/harness/out/mcp.json``) becomes the traffic metrics.
Token usage and model cost are not measured here: Harbor records them per trial
(``result.json``) and the Langfuse plugin on the trace.

Halo, the Langfuse in-app assistant, calls the MCP tools inside its Langfuse deployment and
not through the proxy. Its tool calls are counted from its conversation instead
(``halo.json`` in the agent logs, written by harbor_plugins/halo_agent.py); the transport
metrics (tools/list, requests, protocol version, ttlMs) do not exist for it.

Metrics:
  answer_found              a final answer was extracted from the agent logs
  answer_parsed             it holds a JSON object with the question's required fields
  correct                   the benchmark's scorer accepts it
  mcp_tool_calls            tools/call requests through the proxy
  mcp_tool_call_errors      of those, HTTP errors, JSON-RPC errors and isError results
  mcp_tool_result_bytes     bytes of tool result content returned to the agent
  mcp_tools_list_requests   tools/list requests: how often the client fetched the tool list
  mcp_tools_list_bytes      bytes of those responses
  mcp_requests              every MCP request, handshake included
  mcp_rate_limited          requests answered with HTTP 429
  mcp_protocol_version      categorical: the MCP protocol version(s) the client spoke
  mcp_ttl_ms                categorical: the ttlMs the client was sent on list results
  mcp_ttl_ms_upstream       categorical: the ttlMs the server itself sent
  halo_model                categorical, Halo only: the model its deployment ran it on
  halo_cost_source          categorical, Halo only: trace (computed by Langfuse), estimated (from tokens), partial (a lower bound) or none
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import trial

MCP = Path("/harness/out/mcp.json")
HALO = trial.AGENT_LOGS / "halo.json"


def joined(values) -> str:
    return ",".join(str(v) for v in values or []) or "none"


def main() -> None:
    from tau2_investigation_cases import parse_answer, score

    exp = trial.expected()
    slug, expected_output = exp["slug"], exp["expected_output"]
    answer = trial.final_answer()
    found = parse_answer(answer, expected_output["required"]) if answer else None
    correct = bool(found is not None and score(slug, found, {slug: expected_output["answer"]}))
    mcp = json.loads(MCP.read_text()) if MCP.exists() else {"ok": False}
    halo = json.loads(HALO.read_text()) if HALO.exists() else None
    if halo:
        mcp = {"ok": True, "tool_calls": halo.get("mcp_tool_calls"), "tool_call_errors": halo.get("mcp_tool_call_errors"),
               "tool_result_bytes": halo.get("mcp_tool_result_bytes"), "source": "halo conversation"}

    reward = {
        "answer_found": int(answer is not None),
        "answer_parsed": int(found is not None),
        "correct": int(correct),
        "mcp_tool_calls": int(mcp.get("tool_calls") or 0),
        "mcp_tool_call_errors": int(mcp.get("tool_call_errors") or 0),
        "mcp_tool_result_bytes": int(mcp.get("tool_result_bytes") or 0),
        "mcp_tools_list_requests": int(mcp.get("tools_list_requests") or 0),
        "mcp_tools_list_bytes": int(mcp.get("tools_list_bytes") or 0),
        "mcp_requests": int(mcp.get("requests") or 0),
        "mcp_rate_limited": int(mcp.get("rate_limited") or 0),
    }
    if not mcp.get("ok"):
        comment = "harness error: mcp.json missing"
    elif correct:
        comment = "correct"
    elif found is None:
        comment = "no answer with the required fields"
    else:
        comment = "answer differs from the answer key"
    categorical = {
        "mcp_protocol_version": joined(mcp.get("protocol_versions")),
        "mcp_ttl_ms": joined(mcp.get("ttl_ms_sent")),
        "mcp_ttl_ms_upstream": joined(mcp.get("ttl_ms_upstream")),
    }
    if halo:
        categorical.update(halo_model=str(halo.get("model") or "unknown"),
                           halo_cost_source=str(halo.get("cost_source") or "none"))
    trial.write_results(reward, {
        "categorical": categorical,
        "comment": comment,
        "answer": found,
        "final_answer": (answer or "")[:20000],
        "mcp": mcp,
        **({"halo": halo} if halo else {}),
        "variant": exp.get("variant"),
    })


if __name__ == "__main__":
    main()
