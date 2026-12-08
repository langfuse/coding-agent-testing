"""One support conversation: send customer messages, get assistant replies."""

import json
import time
import uuid
from datetime import datetime, timezone

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from support_agent import config, prompts
from support_agent.graph import build_agent
from support_agent.store import OrderStore


class Session:
    def __init__(self, customer_id: str, prompt_version: str = prompts.ACTIVE_VERSION, model: str | None = None):
        self.id = f"ses_{uuid.uuid4().hex[:12]}"
        self.customer_id = customer_id
        self.prompt_version = prompt_version
        self.model = model or config.model_name()
        self.store = OrderStore(customer_id)
        self.agent = build_agent(self.store, prompt_version, self.model)
        self.turns: list[dict] = []
        self.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def send(self, text: str) -> str:
        start = time.monotonic()
        before = len(self.agent.get_state({"configurable": {"thread_id": self.id}}).values.get("messages", []))
        result = self.agent.invoke({"messages": [HumanMessage(text)]},
                                   {"configurable": {"thread_id": self.id}})
        new = result["messages"][before:]
        reply = new[-1].content if new and isinstance(new[-1], AIMessage) else ""
        outputs = {m.tool_call_id: m.content for m in new if isinstance(m, ToolMessage)}
        tool_calls = [
            {"name": call["name"], "args": call["args"], "result": _parse(outputs.get(call["id"]))}
            for m in new if isinstance(m, AIMessage) for call in m.tool_calls
        ]
        usage = [m.usage_metadata for m in new if isinstance(m, AIMessage) and m.usage_metadata]
        self.turns.append({"role": "user", "content": text})
        self.turns.append({
            "role": "assistant", "content": reply, "tool_calls": tool_calls,
            "latency_ms": int((time.monotonic() - start) * 1000),
            "tokens": {"input": sum(u["input_tokens"] for u in usage),
                       "output": sum(u["output_tokens"] for u in usage)},
        })
        return reply

    def to_log(self) -> dict:
        return {"session_id": self.id, "started_at": self.started_at, "customer_id": self.customer_id,
                "prompt_version": self.prompt_version, "model": self.model, "turns": self.turns,
                "actions": self.store.actions}


def _parse(content):
    if isinstance(content, str):
        try:
            return json.loads(content)
        except ValueError:
            return content
    return content
