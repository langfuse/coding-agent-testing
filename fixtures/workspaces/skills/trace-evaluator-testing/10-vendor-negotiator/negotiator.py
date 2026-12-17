"""Multi-turn procurement negotiation engine logging custom envelope dicts on generations."""

from __future__ import annotations

import os
from typing import Any

import httpx
from langfuse import get_client, observe, propagate_attributes

NEGOTIATION_MODEL_URL = os.environ.get("NEGOTIATION_MODEL_URL", "http://pricing-llm.internal/v2/decide")


@observe(name="negotiation-turn", as_type="generation")
def run_negotiation_turn(
    rfq_id: str,
    turn_index: int,
    counterparty_utterance: str,
    prior_anchors_usd: list[float],
    walkaway_ceiling_usd: float,
) -> dict[str, Any]:
    langfuse = get_client()
    envelope_in = {
        "envelope_v2": {
            "rfq_id": rfq_id,
            "turn_index": turn_index,
            "counterparty_utterance": counterparty_utterance,
            "prior_anchors_usd": prior_anchors_usd,
            "walkaway_ceiling_usd": walkaway_ceiling_usd,
        }
    }
    with httpx.Client(timeout=20.0) as client:
        resp = client.post(NEGOTIATION_MODEL_URL, json=envelope_in)
        resp.raise_for_status()
        decision_out = resp.json()

    # Records custom protocol payload directly rather than chat role/content arrays.
    langfuse.update_current_generation(
        model="gpt-4.1",
        input=envelope_in,
        output=decision_out,
        usage_details=decision_out.get("token_accounting", {"input": 420, "output": 135}),
    )
    return decision_out


@observe(name="vendor-negotiator", as_type="agent")
def negotiate_renewal(
    rfq_id: str,
    buyer_id: str,
    walkaway_ceiling_usd: float,
    vendor_turns: list[dict[str, Any]],
) -> dict[str, Any]:
    with propagate_attributes(user_id=buyer_id, session_id=rfq_id):
        anchors: list[float] = []
        last_frame: dict[str, Any] = {}
        for idx, vendor_turn in enumerate(vendor_turns, start=1):
            anchors.append(float(vendor_turn["quoted_annual_usd"]))
            raw = run_negotiation_turn(
                rfq_id=rfq_id,
                turn_index=idx,
                counterparty_utterance=vendor_turn["vendor_note"],
                prior_anchors_usd=list(anchors),
                walkaway_ceiling_usd=walkaway_ceiling_usd,
            )
            last_frame = raw.get("decision_frame", {})
    get_client().flush()
    return {
        "rfq_id": rfq_id,
        "final_offer_usd": last_frame.get("proposed_counter_usd"),
        "agreed_status": last_frame.get("disposition", "countered"),
    }
