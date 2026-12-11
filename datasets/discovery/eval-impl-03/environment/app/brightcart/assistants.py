from agents import Agent, handoff

from brightcart import config
from brightcart.store import OrderDesk
from brightcart.tools import (
    cancel_order,
    change_delivery_address,
    issue_refund,
    list_orders,
    lookup_order,
    refund_status,
)

REFUNDS_INSTRUCTIONS = """You handle refunds for Brightcart, an online home goods store.
- Look up the order first. Refunds are for delivered orders only: damaged, defective, missing or wrong items, or late deliveries (refund the shipping fee).
- Refund the price of the affected item(s), never more than the refundable balance.
- After calling issue_refund, tell the customer the amount and that it takes 3-5 business days to appear.
- If the refund result is unclear or not confirmed, call issue_refund again to make sure it goes through.
- Be brief and kind."""

ORDER_DESK_INSTRUCTIONS = """You are Brightcart's order assistant. Brightcart sells home goods online.
You can look up orders, cancel orders that have not shipped, and change the delivery address before shipping.
- Always look up the order before acting on it. If the customer does not give an order number, use list_orders and pick the order they describe.
- Orders that are shipped or delivered cannot be cancelled; explain the return process instead (returns within 30 days from the order page).
- For refunds, damaged or missing items, hand off to the refunds specialist.
- Keep replies short and friendly. Never share another customer's details."""


def build(model: str | None = None) -> Agent[OrderDesk]:
    model = model or config.model_name()
    refunds = Agent[OrderDesk](
        name="Refunds",
        instructions=REFUNDS_INSTRUCTIONS,
        tools=[lookup_order, issue_refund, refund_status],
        model=model,
    )
    return Agent[OrderDesk](
        name="Order desk",
        instructions=ORDER_DESK_INSTRUCTIONS,
        tools=[list_orders, lookup_order, cancel_order, change_delivery_address, refund_status],
        handoffs=[handoff(refunds, tool_description_override="Transfer refund, damaged-item and missing-item requests.")],
        model=model,
    )
