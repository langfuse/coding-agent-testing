"""LangGraph travel concierge with an isolated input guardrail and nested visa sub-agent."""

from __future__ import annotations

from typing import TypedDict

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool
from langfuse import get_client, observe, propagate_attributes
from langfuse.langchain import CallbackHandler
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import create_react_agent

guardrail_llm = ChatAnthropic(model="claude-haiku-4-5")
specialist_llm = ChatAnthropic(model="claude-sonnet-4-5")
concierge_llm = ChatAnthropic(model="claude-sonnet-4-5")


@observe(name="visa_specialist_subagent", as_type="agent")
def run_visa_specialist(citizenship: str, origin: str, transit_hub: str, destination: str) -> str:
    handler = CallbackHandler()
    response = specialist_llm.invoke(
        [
            SystemMessage(
                content=(
                    "You are a transit and entry visa compliance specialist. State every mandatory "
                    "transit visa, Schengen Airport Transit Visa (ATV), electronic travel authorization, "
                    "and minimum passport validity rule for the exact route and nationality."
                )
            ),
            HumanMessage(
                content=(
                    f"Traveler citizenship: {citizenship}\n"
                    f"Route: {origin} -> {transit_hub} (layover) -> {destination}\n"
                    "List mandatory visa and passport validity requirements."
                )
            ),
        ],
        config={"callbacks": [handler], "run_name": "visa_rules_llm"},
    )
    return str(response.content)


@tool
def consult_visa_specialist(citizenship: str, origin: str, transit_hub: str, destination: str) -> str:
    """Check entry and airport-transit visa requirements for an international itinerary."""
    return run_visa_specialist(citizenship, origin, transit_hub, destination)


class ConciergeState(TypedDict):
    user_id: str
    request: str
    safety_verdict: str
    itinerary_reply: str


def input_safety_guardrail(state: ConciergeState) -> dict[str, str]:
    handler = CallbackHandler()
    verdict = guardrail_llm.invoke(
        [
            SystemMessage(
                content="Classify whether this travel inquiry is safe to answer. Reply ONLY with SAFE or UNSAFE."
            ),
            HumanMessage(content=state["request"]),
        ],
        config={"callbacks": [handler], "run_name": "input_safety_guardrail"},
    )
    return {"safety_verdict": str(verdict.content).strip()}


def concierge_planner(state: ConciergeState) -> dict[str, str]:
    if state["safety_verdict"] != "SAFE":
        return {"itinerary_reply": "Sorry, I cannot assist with that request."}
    handler = CallbackHandler()
    react_agent = create_react_agent(
        concierge_llm,
        tools=[consult_visa_specialist],
        prompt=(
            "You are Atlas Travel's international itinerary concierge. Always call "
            "consult_visa_specialist for international routes with connections and carry "
            "every visa or passport validity requirement into your final itinerary summary."
        ),
    )
    out = react_agent.invoke(
        {"messages": [HumanMessage(content=state["request"])]},
        config={"callbacks": [handler], "run_name": "concierge_agent"},
    )
    final_msg = out["messages"][-1].content
    return {"itinerary_reply": str(final_msg)}


builder = StateGraph(ConciergeState)
builder.add_node("guardrail", input_safety_guardrail)
builder.add_node("concierge", concierge_planner)
builder.add_edge(START, "guardrail")
builder.add_edge("guardrail", "concierge")
builder.add_edge("concierge", END)
workflow = builder.compile()


@observe(name="travel-concierge", as_type="agent")
def plan_trip(user_id: str, request: str) -> dict[str, str]:
    with propagate_attributes(user_id=user_id):
        final_state = workflow.invoke(
            {"user_id": user_id, "request": request, "safety_verdict": "", "itinerary_reply": ""}
        )
    get_client().flush()
    return {"reply": final_state["itinerary_reply"]}
