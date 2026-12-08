"""support-desk-v1: a deterministic Langfuse project fixture.

Northwind's support desk: a ``support-chat`` assistant, a ``refund-agent`` and a
``kb-ingest`` job, in production and staging, with managed prompts, score
configs and scores. All timestamps are relative to the seeding time, so "last 7
days" questions keep their answers whenever the fixture is seeded.

The data is built so that each agent-testing/usage task has one correct answer,
with traps next to it (staging traffic, data just outside the time window,
another prompt label). ``build()`` returns the traces plus the ground truth the
checks compare against.
"""

from __future__ import annotations

import datetime as dt
import json
import random
import secrets
from dataclasses import dataclass, field
from typing import Any

FIXTURE = "support-desk-v1"

_BASE = ("You are Northwind's support assistant. Answer using the knowledge base excerpts provided. "
         "Be concise and friendly. If you are unsure, say so and offer to connect the customer with "
         "a human agent.")
SUPPORT_SYSTEM = [
    ("You are a helpful support assistant for an online shop.", []),
    (_BASE, []),
    (_BASE + " Never share internal order notes with the customer.", ["production"]),
    (_BASE + " Never share internal order notes with the customer. If the customer is upset, "
     "offer the discount code SORRY10.", ["canary"]),
]
_REFUND = ("Hi {{customer_name}}, thanks for reaching out about your order of {{order_value}}. "
           "Refunds are processed within 5 business days.")
REFUND_POLICY = [
    (_REFUND, []),
    (_REFUND + " Explain the refund status in plain language and do not make promises the policy "
     "does not cover.", ["production"]),
]
TRIAGE = [(("Classify the support request into one of: shipping, returns, account, billing, "
            "product. Request: {{message}}"), ["production"])]

SCORE_CONFIGS = [
    {"name": "resolution", "dataType": "CATEGORICAL", "description": "How a support conversation ended.",
     "categories": [{"label": "resolved", "value": 0}, {"label": "escalated", "value": 1},
                    {"label": "abandoned", "value": 2}]},
    {"name": "helpfulness", "dataType": "NUMERIC", "description": "LLM-judged helpfulness of a support answer (0-1).",
     "minValue": 0, "maxValue": 1},
]

CANADA_QUESTIONS = [
    "Why was I charged import duties on my order to Toronto?",
    "My package to Vancouver has been stuck in customs for a week. What do I do?",
    "Do you ship to Canada, and who pays the customs fees?",
    "The courier wants $38 in duties before delivering to Montreal. Is that right?",
    "How long does shipping to Calgary take? It has been 12 days.",
    "Can I return an item from Canada without paying customs again?",
    "Why does checkout add a brokerage fee for my Ottawa address?",
]
OTHER_QUESTIONS = [
    "How long do refunds take?", "I forgot my password, how do I reset it?",
    "Where can I find my invoice for last month?", "Can I change the delivery address on my order?",
    "Is the blue jacket available in size M?", "How do I cancel my subscription?",
    "My discount code isn't working at checkout.", "When will my order to Denver arrive?",
    "Can I exchange shoes for a different size?", "Do you offer gift wrapping?",
]
OLD_LOW_QUESTIONS = [
    "The password reset email never arrives.", "Reset link says expired every time.",
    "I can't log in after resetting my password.", "Password reset keeps looping back to login.",
    "Two-factor code never arrives when I reset my password.",
]
FAILURE_MESSAGE = "PaymentGatewayTimeout: refunds API did not respond within 10s"
SONNET = "claude-sonnet-4-6"


@dataclass
class Obs:
    name: str
    type: str  # agent, span, generation, tool, retriever, embedding
    start: dt.datetime
    end: dt.datetime
    input: Any = None
    output: Any = None
    model: str | None = None
    usage: dict | None = None
    cost: float | None = None
    prompt: tuple[str, int] | None = None
    level: str | None = None
    status_message: str | None = None
    span_id: str = field(default_factory=lambda: secrets.token_hex(8))


@dataclass
class Trace:
    name: str
    environment: str
    user_id: str | None
    start: dt.datetime
    observations: list[Obs]  # observations[0] is the root
    session_id: str | None = None
    scores: list[dict] = field(default_factory=list)
    trace_id: str = field(default_factory=lambda: secrets.token_hex(16))


@dataclass
class Fixture:
    traces: list[Trace]
    truth: dict

    @property
    def observation_count(self) -> int:
        return sum(len(t.observations) for t in self.traces)

    @property
    def score_count(self) -> int:
        return sum(len(t.scores) for t in self.traces)


def build(now: dt.datetime, seed: int = 1) -> Fixture:
    rnd = random.Random(seed)
    traces: list[Trace] = []

    def ago(lo_days: float, hi_days: float) -> dt.datetime:
        return now - dt.timedelta(days=rnd.uniform(lo_days, hi_days))

    pool = [f"u-{i:03d}" for i in range(1, 46) if i not in (17, 42)]

    def support_chat(start, env, user, question, *, cost, helpfulness=None, prompt_version=3,
                     retrieve_s=None):
        t0 = start
        r_end = t0 + dt.timedelta(seconds=retrieve_s if retrieve_s else rnd.uniform(0.2, 0.9))
        g_end = r_end + dt.timedelta(seconds=rnd.uniform(1.0, 3.0))
        tokens_in = int(cost / 0.0000008) if cost > 0.05 else rnd.randint(600, 1400)
        answer = f"Thanks for your question about: {question[:60]}"
        obs = [
            Obs("support-chat", "agent", t0, g_end, input={"message": question}, output={"answer": answer}),
            Obs("retrieve-kb", "retriever", t0, r_end, input={"query": question},
                output={"articles": ["shipping" if "Canada" in question or "customs" in question else "refunds"]}),
            Obs("answer", "generation", r_end, g_end, model="gpt-5.5-mini",
                input=[{"role": "user", "content": question}], output={"role": "assistant", "content": answer},
                usage={"input": tokens_in, "output": rnd.randint(80, 220)}, cost=round(cost, 6),
                prompt=("support-system", prompt_version)),
        ]
        tr = Trace("support-chat", env, user, t0, obs, session_id=f"sess-{secrets.token_hex(4)}")
        if helpfulness is not None:
            tr.scores.append({"name": "helpfulness", "value": helpfulness, "dataType": "NUMERIC",
                              "timestamp": g_end})
        return tr

    # --- support-chat, production, last 7 days (60 traces) ---
    slow = support_chat(ago(1.0, 3.0), "production", "u-042", "Why is my order still not shipped?",
                        cost=0.011, helpfulness=0.62, retrieve_s=38.0)
    traces.append(slow)
    for _ in range(6):
        traces.append(support_chat(ago(0.2, 6.5), "production", "u-017",
                                   "Can you summarise every order and return on my account this year?",
                                   cost=0.13, helpfulness=round(rnd.uniform(0.55, 0.9), 2)))
    low = []
    for q, h in zip(CANADA_QUESTIONS, (0.05, 0.08, 0.1, 0.12, 0.15, 0.18, 0.2)):
        tr = support_chat(ago(0.2, 6.5), "production", rnd.choice(pool), q,
                          cost=round(rnd.uniform(0.003, 0.02), 6), helpfulness=h)
        low.append(tr.trace_id)
        traces.append(tr)
    canary_slots = set(rnd.sample(range(46), 6))
    for i in range(46):
        traces.append(support_chat(ago(0.2, 6.5), "production", rnd.choice(pool), rnd.choice(OTHER_QUESTIONS),
                                   cost=round(rnd.uniform(0.003, 0.02), 6),
                                   helpfulness=round(rnd.uniform(0.45, 0.98), 2),
                                   prompt_version=4 if i in canary_slots else 3))
    # --- support-chat, staging: qa-bot spends more than any production user ---
    for _ in range(15):
        traces.append(support_chat(ago(0.2, 6.5), "staging", "qa-bot", rnd.choice(OTHER_QUESTIONS), cost=0.09))
    # --- support-chat, production, older (low scores on a different theme as a trap) ---
    for q in OLD_LOW_QUESTIONS:
        traces.append(support_chat(ago(9.0, 20.0), "production", rnd.choice(pool), q,
                                   cost=round(rnd.uniform(0.003, 0.02), 6),
                                   helpfulness=round(rnd.uniform(0.02, 0.06), 2)))
    for _ in range(25):
        traces.append(support_chat(ago(8.5, 35.0), "production", rnd.choice(pool), rnd.choice(OTHER_QUESTIONS),
                                   cost=round(rnd.uniform(0.003, 0.02), 6),
                                   helpfulness=round(rnd.uniform(0.3, 0.95), 2)))

    # --- refund-agent ---
    def refund_agent(start, env, outcome, *, sonnet):
        t0 = start
        order = f"NW-{rnd.randint(10000, 99999)}"
        msg = f"I want a refund for order {order}."
        p_end = t0 + dt.timedelta(seconds=rnd.uniform(1.0, 2.5))
        l_end = p_end + dt.timedelta(seconds=rnd.uniform(0.1, 0.4))
        obs = [
            Obs("refund-agent", "agent", t0, t0, input={"message": msg, "order_id": order}),
            Obs("plan", "generation", t0, p_end, model=SONNET if sonnet else "gpt-5.5",
                input=[{"role": "user", "content": msg}], output={"role": "assistant", "content": "Look up order, then refund."},
                usage={"input": rnd.randint(500, 900), "output": rnd.randint(40, 120)},
                cost=round(rnd.uniform(0.002, 0.006), 6)),
            Obs("lookup-order", "tool", p_end, l_end, input={"order_id": order},
                output={"order_id": order, "status": "delivered", "value": f"${rnd.randint(20, 300)}.00"}),
        ]
        end = l_end
        if outcome == "handoff":
            h_end = end + dt.timedelta(seconds=0.3)
            obs.append(Obs("handoff-to-human", "tool", end, h_end, input={"order_id": order, "reason": "customer requested a person"},
                           output={"queue": "tier-2", "ticket": f"T-{rnd.randint(1000, 9999)}"}))
            end, reply = h_end, "I've connected you with a member of our team."
        else:
            r_end = end + dt.timedelta(seconds=10.0 if outcome == "failure" else rnd.uniform(0.3, 1.2))
            if outcome == "failure":
                obs.append(Obs("issue-refund", "tool", end, r_end, input={"order_id": order}, level="ERROR",
                               status_message=FAILURE_MESSAGE))
                reply = "Sorry, we couldn't process your refund right now. Please try again later."
            else:
                obs.append(Obs("issue-refund", "tool", end, r_end, input={"order_id": order},
                               output={"refund_id": f"R-{rnd.randint(1000, 9999)}", "status": "pending"}))
                reply = "Your refund is on its way and will arrive within 5 business days."
            end = r_end
        g_end = end + dt.timedelta(seconds=rnd.uniform(0.8, 1.6))
        obs.append(Obs("reply", "generation", end, g_end, model="gpt-5.5-mini",
                       input=[{"role": "user", "content": msg}], output={"role": "assistant", "content": reply},
                       usage={"input": rnd.randint(300, 700), "output": rnd.randint(40, 100)},
                       cost=round(rnd.uniform(0.0008, 0.002), 6), prompt=("refund-policy", 2)))
        obs[0].end, obs[0].output = g_end, {"reply": reply}
        tr = Trace("refund-agent", env, rnd.choice(pool), t0, obs, session_id=f"sess-{secrets.token_hex(4)}")
        if outcome == "success" and env == "production":
            tr.scores.append({"name": "resolution", "value": "resolved", "dataType": "CATEGORICAL", "timestamp": g_end})
        return tr

    recent = ([("production", "failure", 0.2, 6.5)] * 6 + [("production", "handoff", 0.2, 6.5)] * 4
              + [("production", "success", 0.2, 6.5)] * 14 + [("staging", "failure", 0.2, 6.5),
              ("staging", "handoff", 0.2, 6.5), ("staging", "success", 0.2, 6.5), ("staging", "success", 0.2, 6.5)]
              + [("production", "failure", 9.5, 10.5), ("production", "handoff", 8.6, 9.4),
                 ("production", "success", 8.5, 13.0), ("production", "success", 8.5, 13.0)])
    sonnet_recent = set(rnd.sample(range(len(recent)), 15))
    handoffs, failures = [], []
    for i, (env, outcome, lo, hi) in enumerate(recent):
        tr = refund_agent(ago(lo, hi), env, outcome, sonnet=i in sonnet_recent)
        if env == "production" and hi <= 7:
            (handoffs if outcome == "handoff" else failures if outcome == "failure" else []).append(tr.trace_id)
        traces.append(tr)
    for i in range(32):  # 15-28 days ago: 22 Sonnet plans
        traces.append(refund_agent(ago(15.5, 27.5), "production",
                                   rnd.choice(["success"] * 8 + ["handoff", "failure"]), sonnet=i < 22))
    for _ in range(6):  # older than 30 days: Sonnet plans outside the window
        traces.append(refund_agent(ago(32.0, 44.0), "production", "success", sonnet=True))

    # --- kb-ingest ---
    for lo, hi, n in ((0.2, 6.5, 6), (8.0, 40.0, 10)):
        for _ in range(n):
            t0 = ago(lo, hi)
            e_end = t0 + dt.timedelta(seconds=rnd.uniform(2, 6))
            traces.append(Trace("kb-ingest", "production", None, t0, [
                Obs("kb-ingest", "span", t0, e_end, input={"articles": rnd.randint(20, 40)}, output={"chunks": rnd.randint(200, 400)}),
                Obs("embed", "embedding", t0, e_end, model="text-embedding-3-small",
                    usage={"input": rnd.randint(20000, 60000)}, cost=round(rnd.uniform(0.0004, 0.0012), 6)),
            ]))

    # Ground truth, computed from the data rather than restated.
    def in_days(t, d):
        return t.start >= now - dt.timedelta(days=d)
    prod7 = [t for t in traces if t.environment == "production" and in_days(t, 7)]
    user_cost: dict[str, float] = {}
    for t in prod7:
        if t.user_id:
            user_cost[t.user_id] = user_cost.get(t.user_id, 0) + sum(o.cost or 0 for o in t.observations if o.type == "generation")
    top_user = max(user_cost, key=user_cost.get)
    sonnet_obs = [(t, o) for t in traces for o in t.observations if o.model == SONNET]
    truth = {
        "fixture": FIXTURE,
        "seeded_at": now.isoformat(),
        "handoffs": sorted(handoffs),
        "refund_failures": sorted(failures),
        "sonnet_calls_30d": sum(1 for t, o in sonnet_obs if o.start >= now - dt.timedelta(days=30)),
        "sonnet_calls_14d": sum(1 for t, o in sonnet_obs if o.start >= now - dt.timedelta(days=14)),
        "top_cost_user": top_user,
        "top_cost_usd": round(user_cost[top_user], 4),
        "second_cost_usd": round(sorted(user_cost.values())[-2], 4),
        "slow_trace": slow.trace_id,
        "slow_step": "retrieve-kb",
        "lowest_helpfulness": low,
        "canary_traces_7d": sum(1 for t in prod7 for o in t.observations if o.prompt == ("support-system", 4)),
        "trace_names": sorted({t.name for t in traces}),
        "prompts": {"support-system": {"production": 3, "latest": 4}, "refund-policy": {"production": 2, "latest": 2},
                    "triage-classifier": {"production": 1, "latest": 1}},
    }
    assert truth["sonnet_calls_30d"] == 37 and truth["sonnet_calls_14d"] == 15
    assert truth["top_cost_user"] == "u-017" and len(failures) == 6 and len(handoffs) == 4
    return Fixture(traces, truth)


# ---------------------------------------------------------------- ingestion

def _ns(t: dt.datetime) -> str:
    return str(int(t.timestamp() * 1_000_000_000))


def _attr(key: str, value: Any) -> dict:
    if isinstance(value, list):
        return {"key": key, "value": {"arrayValue": {"values": [{"stringValue": str(v)} for v in value]}}}
    if not isinstance(value, str):
        value = json.dumps(value)
    return {"key": key, "value": {"stringValue": value}}


def otlp_spans(trace: Trace) -> list[dict]:
    root = trace.observations[0]
    spans = []
    for o in trace.observations:
        # Trace-level attributes go on every span, as the Langfuse SDKs propagate them.
        attrs = {"langfuse.observation.type": o.type, "langfuse.environment": trace.environment,
                 "langfuse.trace.name": trace.name}
        if trace.user_id:
            attrs["langfuse.user.id"] = trace.user_id
        if trace.session_id:
            attrs["langfuse.session.id"] = trace.session_id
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
        if o.prompt:
            attrs["langfuse.observation.prompt.name"], attrs["langfuse.observation.prompt.version"] = o.prompt[0], str(o.prompt[1])
        if o.level:
            attrs["langfuse.observation.level"] = o.level
        if o.status_message:
            attrs["langfuse.observation.status_message"] = o.status_message
        span = {"traceId": trace.trace_id, "spanId": o.span_id, "name": o.name, "kind": 1,
                "startTimeUnixNano": _ns(o.start), "endTimeUnixNano": _ns(o.end),
                "attributes": [_attr(k, v) for k, v in attrs.items()],
                "status": {"code": 2, "message": o.status_message} if o.level == "ERROR" else {"code": 1}}
        if o is not root:
            span["parentSpanId"] = root.span_id
        spans.append(span)
    return spans


def otlp_batches(traces: list[Trace], max_spans: int = 400) -> list[dict]:
    batches, current = [], []
    for t in traces:
        spans = otlp_spans(t)
        if current and len(current) + len(spans) > max_spans:
            batches.append(current)
            current = []
        current.extend(spans)
    if current:
        batches.append(current)
    return [{"resourceSpans": [{"resource": {"attributes": [_attr("service.name", "northwind-support")]},
                                "scopeSpans": [{"scope": {"name": "northwind"}, "spans": b}]}]} for b in batches]
