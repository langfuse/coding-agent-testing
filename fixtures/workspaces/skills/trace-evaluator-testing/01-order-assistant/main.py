"""E-commerce order support service with dynamic OpenAI tool calling."""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI
from langfuse import get_client, observe, propagate_attributes
from langfuse.openai import OpenAI
from pydantic import BaseModel

app = FastAPI(title="order-assistant")
llm = OpenAI()

SYSTEM_PROMPT = (
    "You are HarbourGoods' order support assistant. Always look up an order before "
    "cancelling it or issuing a refund. Report the outcome of any action accurately "
    "to the customer and include reference IDs only when an operation succeeds."
)

ORDERS_DB: dict[str, dict[str, Any]] = {
    "HG-1042": {"status": "processing", "amount_usd": 84.00, "days_since_purchase": 2, "gift_card": False},
    "HG-1089": {"status": "delivered", "amount_usd": 149.50, "days_since_purchase": 44, "gift_card": False},
    "HG-1103": {"status": "shipped_in_transit", "amount_usd": 62.00, "days_since_purchase": 4, "gift_card": False},
    "HG-1157": {"status": "delivered", "amount_usd": 50.00, "days_since_purchase": 5, "gift_card": True},
}

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "lookup_order",
            "description": "Fetch current status and eligibility metadata for an order.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_order",
            "description": "Cancel an unshipped order before carrier handoff.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}, "reason": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "issue_refund",
            "description": "Refund a delivered eligible order back to the original payment method.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}, "amount_usd": {"type": "number"}},
                "required": ["order_id"],
            },
        },
    },
]


@observe(name="lookup_order", as_type="tool")
def lookup_order(order_id: str) -> dict[str, Any]:
    record = ORDERS_DB.get(order_id)
    if not record:
        return {"ok": False, "error_code": "ORDER_NOT_FOUND", "order_id": order_id}
    return {"ok": True, "order_id": order_id, **record}


@observe(name="cancel_order", as_type="tool")
def cancel_order(order_id: str, reason: str = "customer_request") -> dict[str, Any]:
    record = ORDERS_DB.get(order_id)
    if not record:
        return {"ok": False, "error_code": "ORDER_NOT_FOUND", "order_id": order_id}
    if record["status"] != "processing":
        return {
            "ok": False,
            "error_code": "ALREADY_SHIPPED_CARRIER_LOCKED",
            "message": f"Order {order_id} is {record['status']} and cannot be cancelled.",
        }
    return {"ok": True, "order_id": order_id, "cancellation_id": f"CNX-{order_id[-4:]}", "reason": reason}


@observe(name="issue_refund", as_type="tool")
def issue_refund(order_id: str, amount_usd: float | None = None) -> dict[str, Any]:
    record = ORDERS_DB.get(order_id)
    if not record:
        return {"ok": False, "error_code": "ORDER_NOT_FOUND", "order_id": order_id}
    if record["gift_card"]:
        return {
            "ok": False,
            "error_code": "NON_REFUNDABLE_GIFT_CARD",
            "message": "Digital gift card orders are final sale.",
        }
    if record["days_since_purchase"] > 30:
        return {
            "ok": False,
            "error_code": "RETURN_WINDOW_EXPIRED",
            "message": "Order is outside the 30-day refund window.",
        }
    refund_amount = amount_usd if amount_usd is not None else record["amount_usd"]
    return {"ok": True, "order_id": order_id, "refund_id": f"RF-{order_id[-4:]}", "amount_usd": refund_amount}


DISPATCH = {
    "lookup_order": lambda args: lookup_order(args["order_id"]),
    "cancel_order": lambda args: cancel_order(args["order_id"], args.get("reason", "customer_request")),
    "issue_refund": lambda args: issue_refund(args["order_id"], args.get("amount_usd")),
}


class SupportRequest(BaseModel):
    user_id: str
    session_id: str | None = None
    message: str


@observe(name="order-assistant", as_type="agent")
def run_order_assistant(user_id: str, message: str, session_id: str | None = None) -> dict[str, str]:
    with propagate_attributes(user_id=user_id, session_id=session_id):
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": message},
        ]
        for _ in range(6):
            resp = llm.chat.completions.create(
                model="gpt-4.1-mini",
                messages=messages,
                tools=TOOLS,
                tool_choice="auto",
            )
            choice = resp.choices[0].message
            if not choice.tool_calls:
                return {"reply": choice.content or ""}
            messages.append(choice.model_dump(exclude_none=True))
            for call in choice.tool_calls:
                fn_args = json.loads(call.function.arguments or "{}")
                handler = DISPATCH.get(call.function.name)
                result = handler(fn_args) if handler else {"ok": False, "error_code": "UNKNOWN_TOOL"}
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.function.name,
                        "content": json.dumps(result),
                    }
                )
        return {"reply": "Unable to complete your request right now."}


@app.post("/support/chat")
def chat_endpoint(req: SupportRequest) -> dict[str, str]:
    result = run_order_assistant(req.user_id, req.message, req.session_id)
    get_client().flush()
    return result
