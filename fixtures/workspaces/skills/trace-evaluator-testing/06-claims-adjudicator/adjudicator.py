"""Insurance claims adjudication workflow calling an internal LLM HTTP gateway."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx
from langfuse import get_client, observe, propagate_attributes

LLM_GATEWAY_URL = os.environ.get("LLM_GATEWAY_URL", "http://llm-gateway.internal/v1/chat/completions")
LLM_GATEWAY_TOKEN = os.environ.get("LLM_GATEWAY_TOKEN", "internal-dev-token")

POLICIES: dict[str, dict[str, Any]] = {
    "POL-8821": {"coverage_limit_usd": 25_000, "deductible_usd": 1_000, "flood_rider": False},
    "POL-9044": {"coverage_limit_usd": 50_000, "deductible_usd": 500, "flood_rider": True},
}


@observe(name="fetch_policy_schedule", as_type="tool")
def fetch_policy_schedule(policy_id: str) -> dict[str, Any]:
    policy = POLICIES.get(policy_id)
    if not policy:
        return {"found": False, "policy_id": policy_id}
    return {"found": True, "policy_id": policy_id, **policy}


@observe(name="calculate_deductible", as_type="tool")
def calculate_deductible(claimed_loss_usd: float, deductible_usd: float, coverage_limit_usd: float) -> dict[str, float]:
    net_after_deductible = max(0.0, claimed_loss_usd - deductible_usd)
    payable_usd = min(net_after_deductible, coverage_limit_usd)
    return {
        "claimed_loss_usd": claimed_loss_usd,
        "deductible_applied_usd": min(claimed_loss_usd, deductible_usd),
        "payable_usd": round(payable_usd, 2),
    }


@observe(name="record_claim_decision", as_type="tool")
def record_claim_decision(claim_id: str, disposition: str, approved_payout_usd: float) -> dict[str, Any]:
    return {
        "claim_id": claim_id,
        "disposition": disposition,
        "approved_payout_usd": approved_payout_usd,
        "recorded": True,
    }


@observe(name="llm-gateway-completion")
def call_llm_gateway(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"messages": messages, "temperature": 0.0}
    if tools:
        payload["tools"] = tools
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            LLM_GATEWAY_URL,
            headers={"Authorization": f"Bearer {LLM_GATEWAY_TOKEN}"},
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()


@observe(name="claims-adjudicator", as_type="agent")
def adjudicate_claim(claim_id: str, policy_id: str, loss_cause: str, claimed_loss_usd: float) -> dict[str, Any]:
    with propagate_attributes(user_id=policy_id, metadata={"claim_id": claim_id, "loss_cause": loss_cause}):
        schedule = fetch_policy_schedule(policy_id)
        payout = calculate_deductible(
            claimed_loss_usd,
            float(schedule.get("deductible_usd", 0.0)),
            float(schedule.get("coverage_limit_usd", 0.0)),
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "You are Northstar Mutual's claims adjudicator. Deny flood claims when "
                    "flood_rider is false; otherwise approve payable_usd from calculate_deductible."
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "claim_id": claim_id,
                        "loss_cause": loss_cause,
                        "schedule": schedule,
                        "calculation": payout,
                    }
                ),
            },
        ]
        gateway_resp = call_llm_gateway(messages)
        assistant_msg = gateway_resp["choices"][0]["message"]
        decision = json.loads(assistant_msg["content"])
        recorded = record_claim_decision(claim_id, decision["disposition"], decision["approved_payout_usd"])
    get_client().flush()
    return {"claim_id": claim_id, "decision": recorded, "explanation": decision.get("rationale", "")}
