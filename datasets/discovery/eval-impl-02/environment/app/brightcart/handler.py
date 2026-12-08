"""Entry point used by the web backend: one customer request in, reply and tool events out."""

from agents import Runner

from brightcart import assistants, config
from brightcart.store import OrderDesk

MAX_TURNS = 10


def handle(request: str, customer_id: str, model: str | None = None) -> dict:
    config.configure()
    desk = OrderDesk.for_customer(customer_id)
    result = Runner.run_sync(assistants.build(model), request, context=desk, max_turns=MAX_TURNS)
    return {
        "reply": result.final_output,
        "agent": result.last_agent.name,
        "events": desk.events,
        "refunds": desk.refunds,
    }
