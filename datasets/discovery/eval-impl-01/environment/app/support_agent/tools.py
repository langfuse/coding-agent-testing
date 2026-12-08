from langchain_core.tools import tool

from support_agent import config, help_center
from support_agent.store import OrderStore, days_since

RETURN_WINDOW_DAYS = 30
BIKE_RETURN_WINDOW_DAYS = 14


def build_tools(store: OrderStore) -> list:
    """Tools bound to one customer's session."""

    @tool
    def list_recent_orders() -> list[dict]:
        """List the signed-in customer's orders, newest first."""
        orders = sorted(store.orders.values(), key=lambda o: o["placed_at"], reverse=True)
        return [{"order_id": o["order_id"], "placed_at": o["placed_at"], "status": o["status"],
                 "total": o["total"], "items": [i["name"] for i in o["items"]]} for o in orders]

    @tool
    def lookup_order(order_id: str) -> dict:
        """Get status, items, tracking and delivery details for one of the customer's orders."""
        order = store.get(order_id)
        if order is None:
            return {"error": f"No order {order_id} found for this customer."}
        return order

    @tool
    def search_help_center(query: str) -> list[dict]:
        """Search Northpeak help-center articles about policies (returns, refunds, shipping, warranty, ...)."""
        return help_center.search(query)

    @tool
    def start_return(order_id: str, sku: str, reason: str) -> dict:
        """Create a return and a prepaid return label for one item of a delivered order."""
        order = store.get(order_id)
        if order is None:
            return {"error": f"No order {order_id} found for this customer."}
        item = next((i for i in order["items"] if i["sku"] == sku), None)
        if item is None:
            return {"error": f"Item {sku} is not part of order {order_id}."}
        if order["status"] != "delivered":
            return {"error": f"Order is {order['status']}; returns can start after delivery."}
        if item.get("final_sale"):
            return {"error": "Final sale items cannot be returned."}
        window = BIKE_RETURN_WINDOW_DAYS if item["category"] == "bikes" else RETURN_WINDOW_DAYS
        age = days_since(order.get("delivered_at"), config.today())
        if age is not None and age > window:
            return {"error": f"Delivered {age} days ago; the return window for this item is {window} days."}
        label_fee = 0 if order["total"] >= 75 else 7.95
        return store.record("return", order_id=order["order_id"], sku=sku, reason=reason,
                            label_fee=label_fee, label_url="https://returns.northpeak.example/label/"
                            + order["order_id"])

    @tool
    def issue_refund(order_id: str, amount: float, reason: str) -> dict:
        """Refund part or all of an order to the original payment method (damaged, missing or returned items)."""
        order = store.get(order_id)
        if order is None:
            return {"error": f"No order {order_id} found for this customer."}
        if amount <= 0 or amount > order["total"]:
            return {"error": f"Refund amount must be between 0 and the order total ({order['total']})."}
        return store.record("refund", order_id=order["order_id"], amount=round(amount, 2), reason=reason,
                            expected="5-7 business days")

    @tool
    def update_shipping_address(order_id: str, new_address: str) -> dict:
        """Change the shipping address of an order that is still processing."""
        order = store.get(order_id)
        if order is None:
            return {"error": f"No order {order_id} found for this customer."}
        if order["status"] != "processing":
            return {"error": f"Order is {order['status']}; the address can no longer be changed."}
        order["shipping_address"] = new_address
        return store.record("address_change", order_id=order["order_id"], new_address=new_address)

    @tool
    def escalate_to_human(reason: str, summary: str) -> dict:
        """Hand the conversation to a human support specialist."""
        return store.record("escalation", reason=reason, summary=summary,
                            reply_within_hours=config.ESCALATION_HOURS)

    return [list_recent_orders, lookup_order, search_help_center, start_return, issue_refund,
            update_shipping_address, escalate_to_human]
