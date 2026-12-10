from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from support_agent import config, prompts
from support_agent.store import OrderStore
from support_agent.tools import build_tools

CONTEXT_CUSTOMER_TURNS = 3


def recent_context(messages: list) -> list:
    """Keep the model context small: only the last few customer turns and what followed."""
    human_positions = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if len(human_positions) <= CONTEXT_CUSTOMER_TURNS:
        return messages
    return messages[human_positions[-CONTEXT_CUSTOMER_TURNS]:]


def build_agent(store: OrderStore, prompt_version: str = prompts.ACTIVE_VERSION, model: str | None = None):
    tools = build_tools(store)
    llm = ChatOpenAI(model=model or config.model_name(), temperature=0.3, **config.model_endpoint())
    llm_with_tools = llm.bind_tools(tools)
    system = prompts.render(prompt_version, customer_first_name=store.customer()["first_name"])

    def assistant(state: MessagesState):
        reply = llm_with_tools.invoke([SystemMessage(system), *recent_context(state["messages"])])
        return {"messages": [reply]}

    graph = StateGraph(MessagesState)
    graph.add_node("assistant", assistant)
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "assistant")
    graph.add_conditional_edges("assistant", tools_condition)
    graph.add_edge("tools", "assistant")
    return graph.compile(checkpointer=InMemorySaver())
