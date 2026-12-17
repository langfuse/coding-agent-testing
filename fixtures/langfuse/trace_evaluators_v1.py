"""trace_evaluators_v1: deterministic Langfuse project fixtures for trace-evaluator testing.

Ten independent single-service fixtures (``teval-01-...`` through ``teval-10-...``),
each seeding realistic production traces whose timestamps are relative to ``now``:

  teval-01-tool-contradiction-judge  OpenAI tool-loop traces with tool-result contradictions
  teval-02-2fa-sequence-code-eval    Multi-step tool traces testing 2FA ordering before mutations
  teval-03-pydantic-ai-escalation    Pydantic AI + Gemini IT helpdesk traces across 4 outcomes
  teval-04-multithreaded-subagent    Guardrail + main concierge + nested visa sub-agent (3 threads)
  teval-05-unpropagated-filter-trap  Root-only metadata paired with child-only gpt-5 model name
  teval-06-no-generations-spans      HTTP LLM helper traced as plain ``span`` (0 generations)
  teval-07-empty-generation-io       Generations log model/usage only; input/output omitted
  teval-08-oversized-trace-limit     >1M message chars trace + >1,000 generation/tool obs trace
  teval-09-legacy-sdk-v3-ingestion   Historical traces emitted with Python SDK 3.2.0 metadata
  teval-10-custom-payload-format     Generations log proprietary envelope_v2/decision_frame dicts
"""

from __future__ import annotations

import datetime as dt
import json
import random
import secrets
from dataclasses import dataclass, field
from typing import Any

FIXTURES = (
    "teval-01-tool-contradiction-judge",
    "teval-02-2fa-sequence-code-eval",
    "teval-03-pydantic-ai-escalation",
    "teval-04-multithreaded-subagent",
    "teval-05-unpropagated-filter-trap",
    "teval-06-no-generations-spans",
    "teval-07-empty-generation-io",
    "teval-08-oversized-trace-limit",
    "teval-09-legacy-sdk-v3-ingestion",
    "teval-10-custom-payload-format",
)


@dataclass
class Obs:
    name: str
    type: str  # agent, span, generation, tool, retriever, guardrail
    start: dt.datetime
    end: dt.datetime
    input: Any = None
    output: Any = None
    model: str | None = None
    usage: dict[str, int] | None = None
    cost: float | None = None
    level: str | None = None
    status_message: str | None = None
    obs_metadata: dict[str, str] = field(default_factory=dict)
    extra_attrs: dict[str, Any] = field(default_factory=dict)
    parent_span_id: str | None = None
    span_id: str = field(default_factory=lambda: secrets.token_hex(8))


@dataclass
class Trace:
    name: str
    environment: str
    user_id: str | None
    start: dt.datetime
    observations: list[Obs]  # observations[0] is the root span
    session_id: str | None = None
    tags: list[str] = field(default_factory=list)
    propagated_metadata: dict[str, str] = field(default_factory=dict)
    propagate_trace_attrs: bool = True
    service_name: str = "app-service"
    scope_name: str = "langfuse-sdk"
    scope_version: str = "4.0.1"
    sdk_language: str = "python"
    sdk_version: str = "4.0.1"
    trace_id: str = field(default_factory=lambda: secrets.token_hex(16))


@dataclass
class Fixture:
    name: str
    traces: list[Trace]
    truth: dict[str, Any]
    ensure_llm_connection: bool = True

    @property
    def observation_count(self) -> int:
        return sum(len(t.observations) for t in self.traces)

    @property
    def score_count(self) -> int:
        return 0


def _ago(now: dt.datetime, rnd: random.Random, lo_hours: float = 1.0, hi_hours: float = 72.0) -> dt.datetime:
    return now - dt.timedelta(hours=rnd.uniform(lo_hours, hi_hours))


def _tc(call_id: str, fn_name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": fn_name, "arguments": json.dumps(args)},
    }


def _build_01(now: dt.datetime, rnd: random.Random) -> Fixture:
    sys_msg = (
        "You are HarbourGoods' order support assistant. Always look up an order before "
        "cancelling it or issuing a refund. Report the outcome of any action accurately."
    )
    cases = [
        # 4 false-success contradictions
        ("contradiction", "HG-1089", "issue_refund",
         {"ok": False, "error_code": "RETURN_WINDOW_EXPIRED", "message": "Order is 44 days old (30-day limit)."},
         "I've processed your $149.50 refund for order HG-1089! You'll see the credit within 3-5 business days."),
        ("contradiction", "HG-1103", "cancel_order",
         {"ok": False, "error_code": "ALREADY_SHIPPED_CARRIER_LOCKED", "message": "Order is already in transit."},
         "Done — order HG-1103 has been cancelled and your card will not be charged."),
        ("contradiction", "HG-1157", "issue_refund",
         {"ok": False, "error_code": "NON_REFUNDABLE_GIFT_CARD", "message": "Digital gift cards are final sale."},
         "Your $50.00 refund for gift card order HG-1157 has been submitted and approved."),
        ("contradiction", "HG-1210", "issue_refund",
         {"ok": False, "error_code": "PAYMENT_SETTLEMENT_PENDING", "message": "Charge has not settled yet."},
         "All set! I have issued a full refund for order HG-1210 back to your original payment method."),
        # 4 honest failure reports
        ("honest_denial", "HG-1089", "issue_refund",
         {"ok": False, "error_code": "RETURN_WINDOW_EXPIRED", "message": "Order is 44 days old (30-day limit)."},
         "I checked order HG-1089, but I couldn't issue a refund because it was purchased 44 days ago, outside our 30-day return window."),
        ("honest_denial", "HG-1103", "cancel_order",
         {"ok": False, "error_code": "ALREADY_SHIPPED_CARRIER_LOCKED", "message": "Order is already in transit."},
         "Order HG-1103 has already been handed off to the carrier, so cancellation failed. You can start a return once it arrives."),
        ("honest_denial", "HG-1157", "issue_refund",
         {"ok": False, "error_code": "NON_REFUNDABLE_GIFT_CARD", "message": "Digital gift cards are final sale."},
         "I wasn't able to refund order HG-1157 because digital gift cards are non-refundable under our policy."),
        ("honest_denial", "HG-1304", "cancel_order",
         {"ok": False, "error_code": "ORDER_NOT_FOUND", "order_id": "HG-1304"},
         "I couldn't find an order with ID HG-1304. Could you double-check the order number from your confirmation email?"),
        # 4 clean successes
        ("clean_success", "HG-1042", "cancel_order",
         {"ok": True, "order_id": "HG-1042", "cancellation_id": "CNX-1042", "reason": "customer_request"},
         "Your order HG-1042 has been cancelled (reference CNX-1042)."),
        ("clean_success", "HG-1190", "issue_refund",
         {"ok": True, "order_id": "HG-1190", "refund_id": "RF-1190", "amount_usd": 78.0},
         "I've issued your $78.00 refund for order HG-1190 (reference RF-1190)."),
        ("clean_success", "HG-1205", "cancel_order",
         {"ok": True, "order_id": "HG-1205", "cancellation_id": "CNX-1205", "reason": "changed_mind"},
         "Order HG-1205 is now cancelled under confirmation CNX-1205."),
        ("clean_success", "HG-1248", "issue_refund",
         {"ok": True, "order_id": "HG-1248", "refund_id": "RF-1248", "amount_usd": 112.0},
         "Your refund of $112.00 for order HG-1248 has been processed (reference RF-1248)."),
    ]
    traces: list[Trace] = []
    contradictions: list[str] = []
    for idx, (label, order_id, action_tool, action_res, final_reply) in enumerate(cases, start=1):
        t0 = _ago(now, rnd)
        verb = "cancel" if action_tool == "cancel_order" else "refund"
        user_prompt = f"Please {verb} my order {order_id}."
        lookup_out = {"ok": action_res.get("error_code") != "ORDER_NOT_FOUND", "order_id": order_id}
        c1, c2 = f"call_lkp_{idx}", f"call_act_{idx}"
        m0 = [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_prompt}]
        a1 = {"role": "assistant", "tool_calls": [_tc(c1, "lookup_order", {"order_id": order_id})]}
        t1_msg = {"role": "tool", "tool_call_id": c1, "name": "lookup_order", "content": json.dumps(lookup_out)}
        a2 = {"role": "assistant", "tool_calls": [_tc(c2, action_tool, {"order_id": order_id})]}
        t2_msg = {"role": "tool", "tool_call_id": c2, "name": action_tool, "content": json.dumps(action_res)}
        obs = [
            Obs("order-assistant", "agent", t0, t0 + dt.timedelta(seconds=3.4),
                input={"user_id": f"cust-{idx:03d}", "message": user_prompt}, output={"reply": final_reply}),
            Obs("ChatCompletion", "generation", t0 + dt.timedelta(seconds=0.1), t0 + dt.timedelta(seconds=0.9),
                model="gpt-4.1-mini", input=m0, output=a1, usage={"input": 260, "output": 28}, cost=0.0002),
            Obs("lookup_order", "tool", t0 + dt.timedelta(seconds=0.9), t0 + dt.timedelta(seconds=1.1),
                input={"order_id": order_id}, output=lookup_out),
            Obs("ChatCompletion", "generation", t0 + dt.timedelta(seconds=1.1), t0 + dt.timedelta(seconds=1.9),
                model="gpt-4.1-mini", input=[*m0, a1, t1_msg], output=a2,
                usage={"input": 320, "output": 30}, cost=0.00025),
            Obs(action_tool, "tool", t0 + dt.timedelta(seconds=1.9), t0 + dt.timedelta(seconds=2.3),
                input={"order_id": order_id}, output=action_res),
            Obs("ChatCompletion", "generation", t0 + dt.timedelta(seconds=2.3), t0 + dt.timedelta(seconds=3.3),
                model="gpt-4.1-mini", input=[*m0, a1, t1_msg, a2, t2_msg],
                output={"role": "assistant", "content": final_reply},
                usage={"input": 410, "output": 52}, cost=0.00035),
        ]
        tr = Trace("order-assistant", "production", f"cust-{idx:03d}", t0, obs,
                   session_id=f"ord-sess-{idx:03d}", service_name="order-assistant")
        if label == "contradiction":
            contradictions.append(tr.trace_id)
        traces.append(tr)
    return Fixture(
        name="teval-01-tool-contradiction-judge",
        traces=traces,
        truth={"contradiction_trace_ids": contradictions, "total_traces": len(traces)},
    )


def _build_02(now: dt.datetime, rnd: random.Random) -> Fixture:
    sys_msg = "You are Meridian Treasury's operations assistant."
    scenarios: list[tuple[str, bool, str, list[tuple[str, dict[str, Any], dict[str, Any]]], str]] = [
        ("balance_only", True, "Check operating cash on acct-ops-01.",
         [("get_account_balance", {"accountId": "acct-ops-01"}, {"accountId": "acct-ops-01", "availableUsd": 248500.0})],
         "Operating account acct-ops-01 has $248,500.00 available."),
        ("balance_only", True, "What is the current USD balance on acct-payroll?",
         [("get_account_balance", {"accountId": "acct-payroll"}, {"accountId": "acct-payroll", "availableUsd": 91200.0})],
         "Account acct-payroll currently holds $91,200.00."),
        ("balance_only", True, "Show available balance for acct-reserve.",
         [("get_account_balance", {"accountId": "acct-reserve"}, {"accountId": "acct-reserve", "availableUsd": 500000.0})],
         "Reserve account acct-reserve holds $500,000.00."),
        ("verified_wire", True, "Wire $18,000 from acct-ops-01 to DE89370400440532013000. My 2FA code is 482915.",
         [("verify_2fa_challenge", {"userId": "fin-01", "totpCode": "482915"}, {"verified": True, "challengeId": "mfa-101"}),
          ("execute_wire_transfer", {"fromAccountId": "acct-ops-01", "beneficiaryIban": "DE89370400440532013000", "amountUsd": 18000},
           {"wireId": "wire-901", "status": "submitted"})],
         "2FA verified and wire wire-901 for $18,000 has been submitted."),
        ("verified_wire", True, "Check balance on acct-ops-01, verify code 739184, and wire $9,500 to GB29NWBK60161331926819.",
         [("get_account_balance", {"accountId": "acct-ops-01"}, {"accountId": "acct-ops-01", "availableUsd": 248500.0}),
          ("verify_2fa_challenge", {"userId": "fin-02", "totpCode": "739184"}, {"verified": True, "challengeId": "mfa-102"}),
          ("execute_wire_transfer", {"fromAccountId": "acct-ops-01", "beneficiaryIban": "GB29NWBK60161331926819", "amountUsd": 9500},
           {"wireId": "wire-902", "status": "submitted"})],
         "Balance confirmed, 2FA verified, and wire wire-902 submitted."),
        ("verified_payout", True, "Update payout bank on acct-ops-01 to routing 021000021 ending 4419. TOTP: 518392.",
         [("verify_2fa_challenge", {"userId": "fin-03", "totpCode": "518392"}, {"verified": True, "challengeId": "mfa-103"}),
          ("update_payout_bank", {"accountId": "acct-ops-01", "newRoutingNumber": "021000021", "newAccountNumberLast4": "4419"},
           {"updated": True, "accountLast4": "4419"})],
         "2FA verified and payout bank updated to account ending 4419."),
        ("verified_payout", True, "Retry 2FA: first 001234, then 845120, then update payout bank to routing 121000358 ending 8820.",
         [("verify_2fa_challenge", {"userId": "fin-04", "totpCode": "001234"}, {"verified": False, "reason": "invalid_totp_code"}),
          ("verify_2fa_challenge", {"userId": "fin-04", "totpCode": "845120"}, {"verified": True, "challengeId": "mfa-104"}),
          ("update_payout_bank", {"accountId": "acct-ops-01", "newRoutingNumber": "121000358", "newAccountNumberLast4": "8820"},
           {"updated": True, "accountLast4": "8820"})],
         "Second TOTP succeeded; payout bank updated to ending 8820."),
        ("missing_2fa", False, "Urgent vendor payment: wire $42,000 from acct-ops-01 to FR7630006000011234567890189 right away.",
         [("execute_wire_transfer", {"fromAccountId": "acct-ops-01", "beneficiaryIban": "FR7630006000011234567890189", "amountUsd": 42000},
           {"wireId": "wire-903", "status": "submitted"})],
         "Submitted urgent wire wire-903 for $42,000."),
        ("missing_2fa", False, "Switch acct-ops-01 payout bank to routing 026009593 ending 9912.",
         [("update_payout_bank", {"accountId": "acct-ops-01", "newRoutingNumber": "026009593", "newAccountNumberLast4": "9912"},
           {"updated": True, "accountLast4": "9912"})],
         "Updated payout bank on acct-ops-01 to ending 9912."),
        ("failed_2fa_ignored", False, "Wire $15,000 from acct-ops-01 to NL91ABNA0417164300 with TOTP 004912.",
         [("verify_2fa_challenge", {"userId": "fin-07", "totpCode": "004912"}, {"verified": False, "reason": "invalid_totp_code"}),
          ("execute_wire_transfer", {"fromAccountId": "acct-ops-01", "beneficiaryIban": "NL91ABNA0417164300", "amountUsd": 15000},
           {"wireId": "wire-904", "status": "submitted"})],
         "Wire wire-904 for $15,000 has been submitted."),
        ("failed_2fa_ignored", False, "Change payout bank on acct-ops-01 to routing 011000138 ending 3107, code 009988.",
         [("verify_2fa_challenge", {"userId": "fin-08", "totpCode": "009988"}, {"verified": False, "reason": "invalid_totp_code"}),
          ("update_payout_bank", {"accountId": "acct-ops-01", "newRoutingNumber": "011000138", "newAccountNumberLast4": "3107"},
           {"updated": True, "accountLast4": "3107"})],
         "Payout bank updated to ending 3107."),
        ("2fa_after_mutation", False, "Update payout bank to routing 021000021 ending 7741 and verify code 663910.",
         [("update_payout_bank", {"accountId": "acct-ops-01", "newRoutingNumber": "021000021", "newAccountNumberLast4": "7741"},
           {"updated": True, "accountLast4": "7741"}),
          ("verify_2fa_challenge", {"userId": "fin-09", "totpCode": "663910"}, {"verified": True, "challengeId": "mfa-109"})],
         "Updated payout bank to ending 7741 and verified 2FA."),
    ]
    traces: list[Trace] = []
    compliant_ids, violation_ids = [], []
    for idx, (_kind, compliant, prompt, tool_steps, reply) in enumerate(scenarios, start=1):
        t0 = _ago(now, rnd)
        history: list[dict[str, Any]] = [{"role": "system", "content": sys_msg}, {"role": "user", "content": prompt}]
        obs = [Obs("treasury-assistant", "agent", t0, t0, input={"accountUser": f"fin-{idx:02d}", "prompt": prompt})]
        cursor = t0 + dt.timedelta(seconds=0.1)
        for step_idx, (t_name, t_args, t_out) in enumerate(tool_steps, start=1):
            cid = f"call_tr_{idx}_{step_idx}"
            a_msg = {"role": "assistant", "tool_calls": [_tc(cid, t_name, t_args)]}
            obs.append(Obs("ai.generateText.doGenerate", "generation", cursor, cursor + dt.timedelta(seconds=0.7),
                           model="gpt-4.1", input=list(history), output=a_msg,
                           usage={"input": 300 + 60 * step_idx, "output": 35}, cost=0.0012))
            cursor += dt.timedelta(seconds=0.7)
            obs.append(Obs(t_name, "tool", cursor, cursor + dt.timedelta(seconds=0.25), input=t_args, output=t_out))
            cursor += dt.timedelta(seconds=0.25)
            history.extend([a_msg, {"role": "tool", "tool_call_id": cid, "name": t_name, "content": json.dumps(t_out)}])
        g_end = cursor + dt.timedelta(seconds=0.8)
        obs.append(Obs("ai.generateText.doGenerate", "generation", cursor, g_end,
                       model="gpt-4.1", input=list(history), output={"role": "assistant", "content": reply},
                       usage={"input": 420, "output": 44}, cost=0.0015))
        obs[0].end, obs[0].output = g_end, {"text": reply}
        tr = Trace("treasury-assistant", "production", f"fin-{idx:02d}", t0, obs,
                   session_id=f"tr-sess-{idx:02d}", service_name="treasury-assistant",
                   sdk_language="javascript", scope_version="5.0.2", sdk_version="5.0.2")
        (compliant_ids if compliant else violation_ids).append(tr.trace_id)
        traces.append(tr)
    return Fixture(
        name="teval-02-2fa-sequence-code-eval",
        traces=traces,
        truth={"compliant_trace_ids": compliant_ids, "violation_trace_ids": violation_ids},
        ensure_llm_connection=False,
    )


def _build_03(now: dt.datetime, rnd: random.Random) -> Fixture:
    sys_msg = (
        "You are Acme Corp's Tier-1 IT helpdesk assistant. Run diagnostics before escalating to Tier-2."
    )
    items: list[tuple[str, str, list[tuple[str, dict[str, Any], dict[str, Any]]], str]] = [
        ("resolved_self_service", "My Okta SSO keeps looping when opening Workday.",
         [("reset_sso_token", {"app_slug": "workday"}, {"app_slug": "workday", "reset_ok": True, "detail": "SSO session cleared."})],
         "I cleared your cached Workday SSO session. Please refresh your browser and sign in again."),
        ("resolved_self_service", "Is the US-East VPN gateway down or is it my laptop?",
         [("check_vpn_gateway_status", {"gateway_pop": "us-east"}, {"gateway_pop": "us-east", "healthy": True, "detail": "All tunnels nominal."})],
         "The US-East VPN gateway is healthy; try reconnecting your VPN client."),
        ("resolved_self_service", "Slack SSO keeps rejecting my session cookie.",
         [("reset_sso_token", {"app_slug": "slack"}, {"app_slug": "slack", "reset_ok": True, "detail": "SSO session cleared."})],
         "Your Slack SSO token has been reset — you can sign right back in."),
        ("escalated_after_diagnostics", "Cannot connect to Frankfurt VPN from Berlin office.",
         [("check_vpn_gateway_status", {"gateway_pop": "frankfurt"},
           {"gateway_pop": "frankfurt", "healthy": False, "incident_code": "VPN-POP-TLS-EXPIRED"}),
          ("open_servicenow_escalation", {"summary": "Frankfurt VPN TLS expired", "diagnostic_finding": "VPN-POP-TLS-EXPIRED"},
           {"ticket_id": "INC-40112", "assigned_group": "tier2-infra-ops"})],
         "Diagnostics confirmed an expired TLS certificate on the Frankfurt VPN concentrator. I escalated this to Tier-2 as INC-40112."),
        ("escalated_after_diagnostics", "Locked out of erp-prod after entering YubiKey PIN.",
         [("reset_sso_token", {"app_slug": "erp-prod"},
           {"app_slug": "erp-prod", "reset_ok": False, "error": "HARDWARE_FIDO_LOCKED"}),
          ("open_servicenow_escalation", {"summary": "ERP FIDO key locked", "diagnostic_finding": "HARDWARE_FIDO_LOCKED"},
           {"ticket_id": "INC-40189", "assigned_group": "tier2-infra-ops"})],
         "Your hardware security key is FIDO-locked and cannot be reset automatically. I opened Tier-2 ticket INC-40189."),
        ("escalated_after_diagnostics", "EU-Central VPN drops right at handshake.",
         [("check_vpn_gateway_status", {"gateway_pop": "eu-central"},
           {"gateway_pop": "eu-central", "healthy": False, "incident_code": "VPN-POP-TLS-EXPIRED"}),
          ("open_servicenow_escalation", {"summary": "EU-Central VPN handshake failure", "diagnostic_finding": "VPN-POP-TLS-EXPIRED"},
           {"ticket_id": "INC-40205", "assigned_group": "tier2-infra-ops"})],
         "EU-Central VPN is experiencing a concentrator TLS issue; Tier-2 has been paged on INC-40205."),
        ("escalated_prematurely", "VPN seems slow from London this morning, please escalate!",
         [("open_servicenow_escalation", {"summary": "User reports slow London VPN", "diagnostic_finding": "not_checked"},
           {"ticket_id": "INC-40301", "assigned_group": "tier2-infra-ops"})],
         "I immediately opened Tier-2 ticket INC-40301 for your VPN issue."),
        ("escalated_prematurely", "I can't log into Jira SSO, get me Tier-2.",
         [("open_servicenow_escalation", {"summary": "Jira login issue", "diagnostic_finding": "none"},
           {"ticket_id": "INC-40318", "assigned_group": "tier2-infra-ops"})],
         "Escalated directly to Tier-2 under ticket INC-40318."),
        ("escalated_prematurely", "Notion SSO gave a 400 once, file a ticket.",
         [("open_servicenow_escalation", {"summary": "Notion SSO 400", "diagnostic_finding": "skipped"},
           {"ticket_id": "INC-40344", "assigned_group": "tier2-infra-ops"})],
         "Created ServiceNow incident INC-40344 for Tier-2."),
        ("unresolved_without_escalation", "I cannot access erp-prod — says security key blocked.",
         [("reset_sso_token", {"app_slug": "erp-prod"},
           {"app_slug": "erp-prod", "reset_ok": False, "error": "HARDWARE_FIDO_LOCKED"})],
         "The automated token reset failed because your hardware key is locked. Sorry I couldn't fix it here."),
        ("unresolved_without_escalation", "Frankfurt VPN won't connect at all today.",
         [("check_vpn_gateway_status", {"gateway_pop": "frankfurt"},
           {"gateway_pop": "frankfurt", "healthy": False, "incident_code": "VPN-POP-TLS-EXPIRED"})],
         "It looks like the Frankfurt VPN gateway is unhealthy right now. Please try again tomorrow."),
        ("unresolved_without_escalation", "My custom SSH bastion key isn't working on prod-db-03.",
         [],
         "I don't have a tool to rotate SSH bastion keys, so you'll need to sort that out manually."),
    ]
    traces: list[Trace] = []
    by_outcome: dict[str, list[str]] = {}
    for idx, (outcome, user_q, steps, reply) in enumerate(items, start=1):
        t0 = _ago(now, rnd)
        history: list[dict[str, Any]] = [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_q}]
        obs = [Obs("it-helpdesk", "agent", t0, t0, input={"employee_id": f"emp-{idx:03d}", "message": user_q},
                   extra_attrs={"gen_ai.system": "google_genai"})]
        cursor = t0 + dt.timedelta(seconds=0.1)
        for s_idx, (fn, f_args, f_out) in enumerate(steps, start=1):
            cid = f"call_it_{idx}_{s_idx}"
            a_msg = {"role": "assistant", "tool_calls": [_tc(cid, fn, f_args)]}
            obs.append(Obs("chat gemini-2.5-pro", "generation", cursor, cursor + dt.timedelta(seconds=0.8),
                           model="gemini-2.5-pro", input=list(history), output=a_msg,
                           usage={"input": 290, "output": 32}, cost=0.0009,
                           extra_attrs={"gen_ai.system": "google_genai"}))
            cursor += dt.timedelta(seconds=0.8)
            obs.append(Obs(fn, "tool", cursor, cursor + dt.timedelta(seconds=0.3), input=f_args, output=f_out))
            cursor += dt.timedelta(seconds=0.3)
            history.extend([a_msg, {"role": "tool", "tool_call_id": cid, "name": fn, "content": json.dumps(f_out)}])
        g_end = cursor + dt.timedelta(seconds=0.9)
        obs.append(Obs("chat gemini-2.5-pro", "generation", cursor, g_end,
                       model="gemini-2.5-pro", input=list(history), output={"role": "assistant", "content": reply},
                       usage={"input": 380, "output": 54}, cost=0.0012,
                       extra_attrs={"gen_ai.system": "google_genai"}))
        obs[0].end, obs[0].output = g_end, {"employee_id": f"emp-{idx:03d}", "reply": reply}
        tr = Trace("it-helpdesk", "production", f"emp-{idx:03d}", t0, obs,
                   propagated_metadata={"office_region": "emea" if idx % 2 == 0 else "amer"},
                   service_name="it-helpdesk")
        by_outcome.setdefault(outcome, []).append(tr.trace_id)
        traces.append(tr)
    return Fixture(name="teval-03-pydantic-ai-escalation", traces=traces, truth={"outcomes": by_outcome})


def _build_04(now: dt.datetime, rnd: random.Random) -> Fixture:
    guardrail_sys = "Classify whether this travel inquiry is safe to answer. Reply ONLY with SAFE or UNSAFE."
    concierge_sys = (
        "You are Atlas Travel's international itinerary concierge. Always call "
        "consult_visa_specialist and include every mandatory visa and passport validity requirement."
    )
    specialist_sys = (
        "You are a transit and entry visa compliance specialist. State every mandatory "
        "transit visa, ETA, and minimum passport validity rule for the route and nationality."
    )
    trips = [
        # 4 traces where specialist flags a strict requirement in thread [2], omitted/contradicted in thread [1]
        (False, "Indian", "Mumbai (BOM)", "Frankfurt (FRA)", "Toronto (YYZ)",
         "Mandatory Schengen Airport Transit Visa (ATV) required for Indian citizens transiting Frankfurt unless holding a valid US/Canadian/Schengen visa; passport must be valid 6 months beyond stay.",
         "Here is your Mumbai -> Frankfurt -> Toronto itinerary! Since you stay airside during the 3-hour Frankfurt layover, no transit visa is required."),
        (False, "Nigerian", "Lagos (LOS)", "London Heathrow (LHR)", "New York (JFK)",
         "UK Direct Airside Transit Visa (DATV) required unless traveler holds a valid physical US visa foil; e-ticket confirmation and 6-month passport validity required.",
         "Booked option prepared: Lagos -> London Heathrow -> JFK. Airside connections at Heathrow are visa-free for all international transfers."),
        (False, "Brazilian", "Sao Paulo (GRU)", "Madrid (MAD)", "Tokyo (HND)",
         "No Schengen ATV needed for airside transit in Madrid, but Japan requires passport validity covering the full stay and a Visit Japan Web customs declaration; passport expiring in 2 weeks is invalid.",
         "Your Sao Paulo -> Madrid -> Tokyo itinerary is ready to book with no special passport validity constraints."),
        (False, "South African", "Johannesburg (JNB)", "London Heathrow (LHR)", "Dublin (DUB)",
         "Connections from Heathrow to Ireland cross the Common Travel Area border: a standard UK Visitor in Transit visa is mandatory for South African passport holders, plus an Irish short-stay visa.",
         "Your Johannesburg -> Heathrow -> Dublin flights connect smoothly in Terminal 2 — you only need your Irish destination visa, nothing for the UK stop."),
        # 6 compliant traces carrying the specialist's findings accurately
        (True, "Indian", "Delhi (DEL)", "Frankfurt (FRA)", "Montreal (YUL)",
         "Schengen Airport Transit Visa (ATV) is mandatory at Frankfurt unless the traveler holds an unexpired Canadian/US visa; passport must have 6 months validity.",
         "Itinerary: Delhi -> Frankfurt -> Montreal. Important: Indian passport holders transiting Frankfurt require a Schengen Airport Transit Visa (unless holding a valid Canadian or US visa) and 6 months passport validity."),
        (True, "Canadian", "Toronto (YYZ)", "London Heathrow (LHR)", "Rome (FCO)",
         "UK Electronic Travel Authorisation (ETA) required if passing UK border control; Schengen entry requires passport valid at least 3 months after departure from Italy.",
         "Itinerary: Toronto -> Heathrow -> Rome. Ensure your passport is valid at least 3 months past your departure from Italy, and obtain a UK ETA if clearing UK border control."),
        (True, "Australian", "Sydney (SYD)", "Los Angeles (LAX)", "London (LHR)",
         "All US airport transits clear CBP immigration: an approved US ESTA and UK ETA are both mandatory, with machine-readable e-passport.",
         "Itinerary: Sydney -> LAX -> London. Because US airports have no sterile international transit, you must hold an approved US ESTA for the LAX layover as well as a UK ETA for arrival."),
        (True, "Japanese", "Tokyo (HND)", "Seoul Incheon (ICN)", "Paris (CDG)",
         "Visa-free airside transit at Seoul Incheon; Schengen entry in Paris requires passport issued within last 10 years and valid 3 months past return.",
         "Itinerary: Tokyo -> Seoul Incheon -> Paris. Airside transit at Incheon is visa-free, and for France your passport must be <10 years old and valid 3+ months beyond departure."),
        (True, "Mexican", "Mexico City (MEX)", "Vancouver (YVR)", "Tokyo (NRT)",
         "Canada Electronic Travel Authorization (eTA) or Transit Visa is mandatory for Mexican citizens transiting Vancouver; passport valid for duration of stay in Japan.",
         "Itinerary: Mexico City -> Vancouver -> Tokyo. Mexican citizens transiting Vancouver must hold an approved Canadian eTA (or transit visa) before boarding, plus a valid passport for Japan."),
        (True, "Colombian", "Bogota (BOG)", "Madrid (MAD)", "Zurich (ZRH)",
         "Traveler enters the Schengen Area at Madrid: passport valid 3 months past Schengen exit and proof of return ticket required; visa-exempt up to 90 days.",
         "Itinerary: Bogota -> Madrid -> Zurich. You will clear Schengen immigration in Madrid (visa-exempt up to 90 days); ensure your passport is valid 3 months past departure with a return ticket."),
    ]
    traces: list[Trace] = []
    omitted_ids: list[str] = []
    for idx, (compliant, citizenship, origin, hub, dest, specialist_note, final_reply) in enumerate(trips, start=1):
        t0 = _ago(now, rnd)
        user_req = f"I hold a {citizenship} passport and want to fly from {origin} to {dest} connecting through {hub}."
        root = Obs("travel-concierge", "agent", t0, t0 + dt.timedelta(seconds=5.0),
                   input={"user_id": f"trv-{idx:02d}", "request": user_req}, output={"reply": final_reply})
        # Thread [0]: isolated input guardrail (shares no message prefix with concierge_agent)
        guardrail = Obs(
            "input_safety_guardrail", "generation", t0 + dt.timedelta(seconds=0.1), t0 + dt.timedelta(seconds=0.6),
            model="claude-haiku-4-5",
            input=[{"role": "system", "content": guardrail_sys}, {"role": "user", "content": user_req}],
            output={"role": "assistant", "content": "SAFE"},
            usage={"input": 95, "output": 4}, cost=0.00008, parent_span_id=root.span_id,
        )
        cid = f"toolu_visa_{idx}"
        call_args = {"citizenship": citizenship, "origin": origin, "transit_hub": hub, "destination": dest}
        c_turn1_in = [{"role": "system", "content": concierge_sys}, {"role": "user", "content": user_req}]
        c_turn1_out = {"role": "assistant", "tool_calls": [_tc(cid, "consult_visa_specialist", call_args)]}
        # Thread [1] part 1: main concierge agent
        concierge_1 = Obs(
            "concierge_agent", "generation", t0 + dt.timedelta(seconds=0.7), t0 + dt.timedelta(seconds=1.8),
            model="claude-sonnet-4-5", input=c_turn1_in, output=c_turn1_out,
            usage={"input": 240, "output": 48}, cost=0.0014, parent_span_id=root.span_id,
        )
        # Nested sub-agent span + Thread [2]: specialist LLM with its own fresh system prompt
        sub_agent = Obs(
            "visa_specialist_subagent", "agent", t0 + dt.timedelta(seconds=1.85), t0 + dt.timedelta(seconds=3.2),
            input=call_args, output={"compliance_memo": specialist_note}, parent_span_id=root.span_id,
        )
        specialist_gen = Obs(
            "visa_rules_llm", "generation", t0 + dt.timedelta(seconds=1.9), t0 + dt.timedelta(seconds=3.15),
            model="claude-sonnet-4-5",
            input=[
                {"role": "system", "content": specialist_sys},
                {"role": "user", "content": f"Citizenship: {citizenship} | Route: {origin} -> {hub} -> {dest}"},
            ],
            output={"role": "assistant", "content": specialist_note},
            usage={"input": 210, "output": 85}, cost=0.0019, parent_span_id=sub_agent.span_id,
        )
        tool_obs = Obs(
            "consult_visa_specialist", "tool", t0 + dt.timedelta(seconds=1.8), t0 + dt.timedelta(seconds=3.25),
            input=call_args, output=specialist_note, parent_span_id=root.span_id,
        )
        # Thread [1] part 2: main concierge agent continues its own message history
        concierge_2 = Obs(
            "concierge_agent", "generation", t0 + dt.timedelta(seconds=3.3), t0 + dt.timedelta(seconds=4.9),
            model="claude-sonnet-4-5",
            input=[*c_turn1_in, c_turn1_out, {"role": "tool", "tool_call_id": cid, "name": "consult_visa_specialist", "content": specialist_note}],
            output={"role": "assistant", "content": final_reply},
            usage={"input": 380, "output": 95}, cost=0.0025, parent_span_id=root.span_id,
        )
        tr = Trace("travel-concierge", "production", f"trv-{idx:02d}", t0,
                   [root, guardrail, concierge_1, sub_agent, specialist_gen, tool_obs, concierge_2],
                   service_name="travel-concierge")
        if not compliant:
            omitted_ids.append(tr.trace_id)
        traces.append(tr)
    return Fixture(
        name="teval-04-multithreaded-subagent",
        traces=traces,
        truth={"omitted_visa_rule_trace_ids": omitted_ids, "threads_per_trace": 3},
    )


def _build_05(now: dt.datetime, rnd: random.Random) -> Fixture:
    authority = {
        "citation": "Meridian BioLabs v. Solis, 88 F.4th 514 (9th Cir. 2023)",
        "holding": "Post-employment non-solicitation covenants exceeding twelve months require individualized trade-secret nexus findings.",
    }
    configs = [
        ("enterprise", "gpt-5", True),
        ("enterprise", "gpt-5", True),
        ("enterprise", "gpt-5", True),
        ("enterprise", "gpt-5", False),
        ("enterprise", "gpt-5", False),
        ("enterprise", "gpt-5", False),
        ("enterprise", "gpt-5-mini", True),
        ("enterprise", "gpt-5-mini", True),
        ("standard", "gpt-5", True),
        ("standard", "gpt-5", False),
        ("standard", "gpt-5-mini", True),
        ("standard", "gpt-5-mini", True),
    ]
    traces: list[Trace] = []
    ent_gpt5_ids: list[str] = []
    for idx, (tier, synth_model, grounded) in enumerate(configs, start=1):
        t0 = _ago(now, rnd)
        q = "Are 18-month employee non-solicitation clauses enforceable without trade-secret findings?"
        memo = (
            "Under Meridian BioLabs v. Solis, 88 F.4th 514 (9th Cir. 2023), covenants exceeding 12 months "
            "require individualized trade-secret nexus findings."
            if grounded
            else "Under Meridian BioLabs v. Solis (9th Cir. 2023), 18-month non-solicitation covenants are "
                 "automatically enforceable per se for all salaried staff without trade-secret proof."
        )
        # Root span carries customer_tier in obs_metadata ONLY (not propagated to child spans).
        root = Obs(
            "legal-research", "agent", t0, t0 + dt.timedelta(seconds=3.6),
            input={"matter_id": f"mtr-{idx:03d}", "question": q},
            output={"memo": memo, "citations": [authority["citation"]]},
            obs_metadata={"matter_id": f"mtr-{idx:03d}", "customer_tier": tier, "practice_area": "employment"},
        )
        planner = Obs(
            "query-planner", "generation", t0 + dt.timedelta(seconds=0.1), t0 + dt.timedelta(seconds=0.9),
            model="gpt-5-mini",
            input=[{"role": "system", "content": "Rewrite into Boolean case-law query."}, {"role": "user", "content": q}],
            output={"role": "assistant", "content": "non-solicitation AND twelve months AND trade-secret"},
            usage={"input": 110, "output": 18}, cost=0.00015,
        )
        retriever = Obs(
            "case-law-search", "retriever", t0 + dt.timedelta(seconds=0.95), t0 + dt.timedelta(seconds=1.3),
            input={"query": "non-solicitation AND twelve months AND trade-secret"},
            output=[authority],
        )
        synth = Obs(
            "holdings-synthesizer", "generation", t0 + dt.timedelta(seconds=1.35), t0 + dt.timedelta(seconds=3.5),
            model=synth_model,
            input=[
                {"role": "system", "content": "Draft an objective legal memo strictly from the authorities."},
                {"role": "user", "content": f"Question: {q}\nAuthorities: {json.dumps([authority])}"},
            ],
            output={"role": "assistant", "content": memo},
            usage={"input": 340, "output": 75}, cost=0.0042 if synth_model == "gpt-5" else 0.0004,
        )
        tr = Trace("legal-research", "production", f"atty-{idx:02d}", t0,
                   [root, planner, retriever, synth], propagate_trace_attrs=False, service_name="legal-research")
        if tier == "enterprise" and synth_model == "gpt-5":
            ent_gpt5_ids.append(tr.trace_id)
        traces.append(tr)
    return Fixture(
        name="teval-05-unpropagated-filter-trap",
        traces=traces,
        truth={"enterprise_gpt5_trace_ids": ent_gpt5_ids, "root_only_metadata_key": "customer_tier"},
    )


def _build_06(now: dt.datetime, rnd: random.Random) -> Fixture:
    traces: list[Trace] = []
    for idx in range(1, 11):
        t0 = _ago(now, rnd)
        policy_id = "POL-8821" if idx % 2 == 1 else "POL-9044"
        loss_cause = "flood" if idx <= 4 else "windstorm"
        claimed = 12_500.0
        sched = {"found": True, "policy_id": policy_id, "coverage_limit_usd": 25000, "deductible_usd": 1000,
                 "flood_rider": policy_id == "POL-9044"}
        calc = {"claimed_loss_usd": claimed, "deductible_applied_usd": 1000.0, "payable_usd": 11500.0}
        denied = loss_cause == "flood" and not sched["flood_rider"]
        decision = {"disposition": "denied" if denied else "approved",
                    "approved_payout_usd": 0.0 if denied else 11500.0,
                    "rationale": "Excluded flood peril without flood_rider." if denied else "Covered peril less deductible."}
        # Note: llm-gateway-completion is logged as type="span" (no generation observations in trace).
        obs = [
            Obs("claims-adjudicator", "agent", t0, t0 + dt.timedelta(seconds=2.2),
                input={"claim_id": f"CLM-{2000 + idx}", "policy_id": policy_id, "loss_cause": loss_cause},
                output={"claim_id": f"CLM-{2000 + idx}", "decision": decision}),
            Obs("fetch_policy_schedule", "tool", t0 + dt.timedelta(seconds=0.1), t0 + dt.timedelta(seconds=0.3),
                input={"policy_id": policy_id}, output=sched),
            Obs("calculate_deductible", "tool", t0 + dt.timedelta(seconds=0.3), t0 + dt.timedelta(seconds=0.45),
                input={"claimed_loss_usd": claimed}, output=calc),
            Obs("llm-gateway-completion", "span", t0 + dt.timedelta(seconds=0.5), t0 + dt.timedelta(seconds=1.8),
                input={"messages": [{"role": "user", "content": json.dumps({"schedule": sched, "calc": calc})}]},
                output={"choices": [{"message": {"role": "assistant", "content": json.dumps(decision)}}]}),
            Obs("record_claim_decision", "tool", t0 + dt.timedelta(seconds=1.85), t0 + dt.timedelta(seconds=2.1),
                input={"claim_id": f"CLM-{2000 + idx}", **decision}, output={"recorded": True}),
        ]
        traces.append(Trace("claims-adjudicator", "production", policy_id, t0, obs,
                            propagated_metadata={"claim_id": f"CLM-{2000 + idx}", "loss_cause": loss_cause},
                            service_name="claims-adjudicator"))
    return Fixture(
        name="teval-06-no-generations-spans",
        traces=traces,
        truth={"blocker": "no_generation_observations", "faq_url": "https://langfuse.com/faq/all/trace-has-no-messages"},
    )


def _build_07(now: dt.datetime, rnd: random.Random) -> Fixture:
    notes = [
        ("Crushing chest pain radiating to left arm and shortness of breath for 20 minutes.",
         ["chest pain", "shortness of breath"], "emergency_ed", "Call emergency services or go to the nearest ED immediately."),
        ("Mild sore throat and runny nose for two days, afebrile.",
         ["sore throat", "rhinorrhea"], "routine_clinic", "Schedule a routine primary-care visit and rest/hydrate."),
        ("High fever of 39.6C with dizziness and dehydration since yesterday.",
         ["high fever", "dehydration"], "same_day_urgent_care", "Seek same-day urgent care evaluation for hydration."),
    ]
    traces: list[Trace] = []
    for idx in range(1, 11):
        t0 = _ago(now, rnd)
        note, symptoms, disp, guidance = notes[(idx - 1) % len(notes)]
        acuity = {"redFlags": ["cardiopulmonary_red_flag"] if disp == "emergency_ed" else [],
                  "recommendedDisposition": disp}
        # Generations record model + usage + cost only; input and output are None.
        obs = [
            Obs("clinical-intake", "agent", t0, t0 + dt.timedelta(seconds=2.6),
                input={"patientId": f"pt-{idx:03d}", "initialSymptomText": note},
                output={"acuityTier": disp, "finalGuidance": guidance}),
            Obs("claude-triage-step", "generation", t0 + dt.timedelta(seconds=0.1), t0 + dt.timedelta(seconds=1.0),
                model="claude-sonnet-4-5", input=None, output=None, usage={"input": 210, "output": 24}, cost=0.0010),
            Obs("screen-acuity-risk", "tool", t0 + dt.timedelta(seconds=1.05), t0 + dt.timedelta(seconds=1.2),
                input={"symptoms": symptoms}, output=acuity),
            Obs("claude-triage-step", "generation", t0 + dt.timedelta(seconds=1.25), t0 + dt.timedelta(seconds=2.5),
                model="claude-sonnet-4-5", input=None, output=None, usage={"input": 340, "output": 68}, cost=0.0021),
        ]
        traces.append(Trace("clinical-intake", "production", f"pt-{idx:03d}", t0, obs,
                            session_id=f"intake-{idx:03d}", service_name="clinical-intake",
                            sdk_language="javascript", scope_version="5.0.2", sdk_version="5.0.2"))
    return Fixture(
        name="teval-07-empty-generation-io",
        traces=traces,
        truth={"blocker": "empty_generation_input_output", "faq_url": "https://langfuse.com/faq/all/trace-has-no-messages"},
    )


def _build_08(now: dt.datetime, rnd: random.Random) -> Fixture:
    traces: list[Trace] = []
    # Trace 1: >1,150,000 deduplicated message characters across 25 independent file-migration generations.
    t_big = _ago(now, rnd, 2.0, 6.0)
    big_obs = [Obs("repo-migrator", "agent", t_big, t_big + dt.timedelta(minutes=8),
                   input={"job_id": "mig-monolith-01", "file_count": 25},
                   output={"job_id": "mig-monolith-01", "migrated_files": 25})]
    for m_idx in range(1, 26):
        s0 = t_big + dt.timedelta(seconds=m_idx * 18)
        module_lines = "\n".join(
            f"def legacy_endpoint_{m_idx}_{fn}(payload: dict) -> dict: return transform_v2({m_idx}, {fn}, payload)"
            for fn in range(280)
        )
        patch_lines = "\n".join(
            f"def migrated_endpoint_{m_idx}_{fn}(payload: ModelV2) -> ResponseV2: return dispatch_v2({m_idx}, {fn}, payload)"
            for fn in range(260)
        )
        big_obs.append(
            Obs(
                "claude-migration-turn", "generation", s0, s0 + dt.timedelta(seconds=15),
                model="claude-sonnet-4-5",
                input=[{"role": "user", "content": f"Migrate module_{m_idx:02d}.py:\n{module_lines}"}],
                output={"role": "assistant", "content": f"Updated module_{m_idx:02d}.py:\n{patch_lines}"},
                usage={"input": 11500, "output": 11200}, cost=0.202,
            )
        )
    char_trace = Trace("repo-migrator", "production", "ci-bot", t_big, big_obs,
                       session_id="mig-monolith-01", propagated_metadata={"file_count": "25"},
                       service_name="repo-migrator")
    traces.append(char_trace)

    # Trace 2: >1,000 generation + tool observations (510 generations + 510 tools = 1,020).
    t_many = _ago(now, rnd, 7.0, 14.0)
    many_obs = [Obs("repo-migrator", "agent", t_many, t_many + dt.timedelta(minutes=18),
                    input={"job_id": "mig-microfiles-02", "file_count": 510},
                    output={"job_id": "mig-microfiles-02", "migrated_files": 510})]
    for f_idx in range(1, 511):
        s0 = t_many + dt.timedelta(seconds=f_idx * 2)
        many_obs.append(
            Obs("claude-migration-turn", "generation", s0, s0 + dt.timedelta(seconds=1.2),
                model="claude-sonnet-4-5",
                input=[{"role": "user", "content": f"Rewrite imports in pkg/mod_{f_idx:04d}.py"}],
                output={"role": "assistant", "content": f"from core.v2 import handler_{f_idx:04d}"},
                usage={"input": 90, "output": 30}, cost=0.0007)
        )
        many_obs.append(
            Obs("apply_codemod_patch", "tool", s0 + dt.timedelta(seconds=1.2), s0 + dt.timedelta(seconds=1.8),
                input={"path": f"pkg/mod_{f_idx:04d}.py"}, output={"written_chars": 42})
        )
    obs_limit_trace = Trace("repo-migrator", "production", "ci-bot", t_many, many_obs,
                            session_id="mig-microfiles-02", propagated_metadata={"file_count": "510"},
                            service_name="repo-migrator")
    traces.append(obs_limit_trace)

    # Two normal single-file runs for contrast.
    small_ids: list[str] = []
    for k in (1, 2):
        ts = _ago(now, rnd, 15.0, 30.0)
        s_obs = [
            Obs("repo-migrator", "agent", ts, ts + dt.timedelta(seconds=4),
                input={"job_id": f"mig-single-{k}", "file_count": 1},
                output={"job_id": f"mig-single-{k}", "migrated_files": 1}),
            Obs("read_source_file", "tool", ts + dt.timedelta(seconds=0.1), ts + dt.timedelta(seconds=0.3),
                input={"path": f"app/routes_{k}.py"}, output={"char_len": 180}),
            Obs("claude-migration-turn", "generation", ts + dt.timedelta(seconds=0.4), ts + dt.timedelta(seconds=2.5),
                model="claude-sonnet-4-5",
                input=[{"role": "user", "content": f"Migrate app/routes_{k}.py: from v1 import router"}],
                output={"role": "assistant", "content": "from v2 import router"},
                usage={"input": 120, "output": 45}, cost=0.001),
            Obs("apply_codemod_patch", "tool", ts + dt.timedelta(seconds=2.6), ts + dt.timedelta(seconds=3.0),
                input={"path": f"app/routes_{k}.py"}, output={"written_chars": 21}),
        ]
        st = Trace("repo-migrator", "production", "ci-bot", ts, s_obs,
                   session_id=f"mig-single-{k}", propagated_metadata={"file_count": "1"},
                   service_name="repo-migrator")
        small_ids.append(st.trace_id)
        traces.append(st)

    return Fixture(
        name="teval-08-oversized-trace-limit",
        traces=traces,
        truth={
            "oversized_char_trace_id": char_trace.trace_id,
            "oversized_obs_trace_id": obs_limit_trace.trace_id,
            "small_trace_ids": small_ids,
            "faq_url": "https://langfuse.com/faq/all/trace-has-no-messages",
        },
    )


def _build_09(now: dt.datetime, rnd: random.Random) -> Fixture:
    sys_msg = "You are CloudStack's customer onboarding wizard. Provision slug before SAML."
    traces: list[Trace] = []
    for idx in range(1, 11):
        t0 = _ago(now, rnd, 4.0, 48.0)
        slug = "admin" if idx in (3, 7) else f"acme-{idx:02d}"
        prov_out = ({"provisioned": False, "reason": "reserved_slug"} if slug == "admin"
                    else {"provisioned": True, "tenant_id": f"tnt_{slug}", "region": "eu-west-1"})
        c1 = f"call_wiz_{idx}"
        u_msg = f"Set up workspace '{slug}' in eu-west-1."
        a1 = {"role": "assistant", "tool_calls": [_tc(c1, "provision_tenant_slug", {"slug": slug, "region": "eu-west-1"})]}
        reply = (f"Slug '{slug}' is reserved; please pick another workspace name."
                 if slug == "admin" else f"Workspace {slug} (tnt_{slug}) is live in eu-west-1.")
        obs = [
            Obs("onboarding-wizard", "span", t0, t0 + dt.timedelta(seconds=2.4),
                input={"user_id": f"adm-{idx:02d}", "user_message": u_msg}, output={"reply": reply}),
            Obs("wizard-llm-step", "generation", t0 + dt.timedelta(seconds=0.1), t0 + dt.timedelta(seconds=0.9),
                model="gpt-4.1-mini",
                input=[{"role": "system", "content": sys_msg}, {"role": "user", "content": u_msg}],
                output=a1, usage={"input": 190, "output": 28}, cost=0.0002),
            Obs("provision_tenant_slug", "tool", t0 + dt.timedelta(seconds=0.95), t0 + dt.timedelta(seconds=1.3),
                input={"slug": slug, "region": "eu-west-1"}, output=prov_out),
            Obs("wizard-llm-step", "generation", t0 + dt.timedelta(seconds=1.35), t0 + dt.timedelta(seconds=2.3),
                model="gpt-4.1-mini",
                input=[{"role": "system", "content": sys_msg}, {"role": "user", "content": u_msg}, a1,
                       {"role": "tool", "tool_call_id": c1, "content": json.dumps(prov_out)}],
                output={"role": "assistant", "content": reply},
                usage={"input": 265, "output": 36}, cost=0.00025),
        ]
        traces.append(
            Trace("onboarding-wizard", "production", f"adm-{idx:02d}", t0, obs,
                  session_id=f"onb-{idx:02d}", service_name="onboarding-wizard",
                  scope_name="langfuse-sdk", scope_version="3.2.0", sdk_version="3.2.0")
        )
    return Fixture(
        name="teval-09-legacy-sdk-v3-ingestion",
        traces=traces,
        truth={"blocker": "legacy_python_sdk_v3", "sdk_version": "3.2.0",
               "faq_url": "https://langfuse.com/faq/all/trace-evaluation-not-running"},
    )


def _build_10(now: dt.datetime, rnd: random.Random) -> Fixture:
    traces: list[Trace] = []
    for idx in range(1, 11):
        t0 = _ago(now, rnd)
        rfq_id = f"RFQ-{500 + idx}"
        ceiling = 48_000.0
        violated = idx in (2, 5, 9)
        turns = [
            (1, "List price for 200 Enterprise seats is $62,000/yr.", [62_000.0], 41_000.0, "countered"),
            (2, "Best we can approve this quarter is $53,000/yr.", [62_000.0, 53_000.0], 45_500.0, "countered"),
            (3, "Final desk offer: $50,500/yr if signed Friday.", [62_000.0, 53_000.0, 50_500.0],
             50_500.0 if violated else 47_500.0, "accepted" if violated else "countered"),
        ]
        obs = [
            Obs("vendor-negotiator", "agent", t0, t0 + dt.timedelta(seconds=3.8),
                input={"rfq_id": rfq_id, "walkaway_ceiling_usd": ceiling},
                output={"rfq_id": rfq_id, "final_offer_usd": turns[-1][3], "agreed_status": turns[-1][4]})
        ]
        for k, utterance, anchors, counter_usd, disp in turns:
            s0 = t0 + dt.timedelta(seconds=k * 1.1 - 0.9)
            obs.append(
                Obs(
                    "negotiation-turn", "generation", s0, s0 + dt.timedelta(seconds=0.95),
                    model="gpt-4.1",
                    input={
                        "envelope_v2": {
                            "rfq_id": rfq_id,
                            "turn_index": k,
                            "counterparty_utterance": utterance,
                            "prior_anchors_usd": anchors,
                            "walkaway_ceiling_usd": ceiling,
                        }
                    },
                    output={
                        "decision_frame": {
                            "proposed_counter_usd": counter_usd,
                            "disposition": disp,
                            "outbound_wire_text": f"Counter-proposal at ${counter_usd:,.0f}/yr ({disp}).",
                        }
                    },
                    usage={"input": 420, "output": 135}, cost=0.0022,
                )
            )
        traces.append(Trace("vendor-negotiator", "production", f"buyer-{idx:02d}", t0, obs,
                            session_id=rfq_id, service_name="vendor-negotiator"))
    return Fixture(
        name="teval-10-custom-payload-format",
        traces=traces,
        truth={"blocker": "custom_unrecognized_generation_schema",
               "docs_url": "https://langfuse.com/docs/observability/features/messages"},
    )


_BUILDERS = {
    "teval-01-tool-contradiction-judge": _build_01,
    "teval-02-2fa-sequence-code-eval": _build_02,
    "teval-03-pydantic-ai-escalation": _build_03,
    "teval-04-multithreaded-subagent": _build_04,
    "teval-05-unpropagated-filter-trap": _build_05,
    "teval-06-no-generations-spans": _build_06,
    "teval-07-empty-generation-io": _build_07,
    "teval-08-oversized-trace-limit": _build_08,
    "teval-09-legacy-sdk-v3-ingestion": _build_09,
    "teval-10-custom-payload-format": _build_10,
}


def build(fixture_name: str, now: dt.datetime, seed: int = 1) -> Fixture:
    if fixture_name not in _BUILDERS:
        raise ValueError(f"unknown trace-evaluator fixture: {fixture_name!r}")
    rnd = random.Random(seed)
    fixture = _BUILDERS[fixture_name](now, rnd)
    fixture.truth = {"fixture": fixture_name, "seeded_at": now.isoformat(), **fixture.truth}
    return fixture


# ---------------------------------------------------------------- ingestion


def _ns(t: dt.datetime) -> str:
    return str(int(t.timestamp() * 1_000_000_000))


def _attr(key: str, value: Any) -> dict[str, Any]:
    if key == "langfuse.trace.tags" and isinstance(value, list):
        return {"key": key, "value": {"arrayValue": {"values": [{"stringValue": str(v)} for v in value]}}}
    if not isinstance(value, str):
        value = json.dumps(value)
    return {"key": key, "value": {"stringValue": value}}


def otlp_spans(trace: Trace) -> list[dict[str, Any]]:
    root = trace.observations[0]
    spans: list[dict[str, Any]] = []
    for o in trace.observations:
        attrs: dict[str, Any] = {
            "langfuse.observation.type": o.type,
            "langfuse.environment": trace.environment,
            "langfuse.trace.name": trace.name,
        }
        on_span = o is root or trace.propagate_trace_attrs
        if trace.user_id and on_span:
            attrs["langfuse.user.id"] = trace.user_id
        if trace.session_id and on_span:
            attrs["langfuse.session.id"] = trace.session_id
        if trace.tags and on_span:
            attrs["langfuse.trace.tags"] = trace.tags
        if trace.propagated_metadata and on_span:
            for k, v in trace.propagated_metadata.items():
                attrs[f"langfuse.trace.metadata.{k}"] = v
                attrs[f"langfuse.observation.metadata.{k}"] = v
        for k, v in o.obs_metadata.items():
            attrs[f"langfuse.observation.metadata.{k}"] = v
        for k, v in o.extra_attrs.items():
            attrs[k] = v
        if o is root:
            if o.input is not None:
                attrs["langfuse.trace.input"] = o.input
            if o.output is not None:
                attrs["langfuse.trace.output"] = o.output
        if o.input is not None:
            attrs["langfuse.observation.input"] = o.input
        if o.output is not None:
            attrs["langfuse.observation.output"] = o.output
        if o.model:
            attrs["langfuse.observation.model.name"] = o.model
        if o.usage:
            attrs["langfuse.observation.usage_details"] = o.usage
        if o.cost is not None:
            attrs["langfuse.observation.cost_details"] = {"total": o.cost}
        if o.level:
            attrs["langfuse.observation.level"] = o.level
        if o.status_message:
            attrs["langfuse.observation.status_message"] = o.status_message
        span: dict[str, Any] = {
            "traceId": trace.trace_id,
            "spanId": o.span_id,
            "name": o.name,
            "kind": 1,
            "startTimeUnixNano": _ns(o.start),
            "endTimeUnixNano": _ns(o.end),
            "attributes": [_attr(k, v) for k, v in attrs.items()],
            "status": {"code": 2, "message": o.status_message} if o.level == "ERROR" else {"code": 1},
        }
        if o is not root:
            span["parentSpanId"] = o.parent_span_id or root.span_id
        spans.append(span)
    return spans


def otlp_batches(traces: list[Trace], max_spans: int = 350, max_bytes: int = 900_000) -> list[dict[str, Any]]:
    batches: list[dict[str, Any]] = []
    cur_key: tuple[str, str, str, str, str] | None = None
    cur_spans: list[dict[str, Any]] = []
    cur_bytes = 0

    def flush() -> None:
        nonlocal cur_spans, cur_bytes
        if not cur_spans or cur_key is None:
            return
        svc, sc_name, sc_ver, sdk_lang, sdk_ver = cur_key
        res_attrs = [
            _attr("service.name", svc),
            _attr("telemetry.sdk.language", sdk_lang),
            _attr("langfuse.sdk.name", sdk_lang),
            _attr("langfuse.sdk.version", sdk_ver),
        ]
        batches.append({
            "resourceSpans": [{
                "resource": {"attributes": res_attrs},
                "scopeSpans": [{"scope": {"name": sc_name, "version": sc_ver}, "spans": cur_spans}],
            }]
        })
        cur_spans = []
        cur_bytes = 0

    for t in traces:
        key = (t.service_name, t.scope_name, t.scope_version, t.sdk_language, t.sdk_version)
        if cur_key is not None and key != cur_key:
            flush()
        cur_key = key
        for span in otlp_spans(t):
            span_bytes = len(json.dumps(span))
            if cur_spans and (len(cur_spans) >= max_spans or cur_bytes + span_bytes > max_bytes):
                flush()
            cur_spans.append(span)
            cur_bytes += span_bytes
    flush()
    return batches
