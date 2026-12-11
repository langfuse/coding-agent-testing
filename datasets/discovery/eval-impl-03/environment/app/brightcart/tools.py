from dataclasses import asdict

from agents import RunContextWrapper, function_tool

from brightcart.store import OrderDesk


def _public(order: dict) -> dict:
    return {k: v for k, v in order.items() if k != "customer_id"}


@function_tool
def list_orders(ctx: RunContextWrapper[OrderDesk]) -> list[dict]:
    """List the customer's orders, newest first."""
    desk = ctx.context
    orders = sorted(desk.orders.values(), key=lambda o: o["placed_at"], reverse=True)
    result = [{"order_id": o["order_id"], "placed_at": o["placed_at"], "status": o["status"],
               "total": o["total"], "items": [i["name"] for i in o["items"]]} for o in orders]
    return desk.log("list_orders", {}, {"orders": result})["orders"]


@function_tool
def lookup_order(ctx: RunContextWrapper[OrderDesk], order_id: str) -> dict:
    """Get the details of one order (status, items, delivery, payment, refunds)."""
    desk = ctx.context
    order = desk.get(order_id)
    result = _public(order) if order else {"error": f"order {order_id} not found for this customer"}
    return desk.log("lookup_order", {"order_id": order_id}, result)


@function_tool
def cancel_order(ctx: RunContextWrapper[OrderDesk], order_id: str, reason: str) -> dict:
    """Cancel an order that has not shipped yet."""
    desk = ctx.context
    order = desk.get(order_id)
    if order is None:
        result = {"error": f"order {order_id} not found for this customer"}
    elif order["status"] not in ("placed", "processing"):
        result = {"error": f"order is {order['status']} and can no longer be cancelled"}
    else:
        order["status"] = "cancelled"
        result = {"order_id": order["order_id"], "status": "cancelled", "refund_amount": order["total"]}
    return desk.log("cancel_order", {"order_id": order_id, "reason": reason}, result)


@function_tool
def change_delivery_address(ctx: RunContextWrapper[OrderDesk], order_id: str, new_address: str) -> dict:
    """Change the delivery address of an order that has not shipped yet."""
    desk = ctx.context
    order = desk.get(order_id)
    if order is None:
        result = {"error": f"order {order_id} not found for this customer"}
    elif order["status"] not in ("placed", "processing"):
        result = {"error": f"order is {order['status']}; the address cannot be changed"}
    else:
        order["delivery_address"] = new_address
        result = {"order_id": order["order_id"], "delivery_address": new_address}
    return desk.log("change_delivery_address", {"order_id": order_id, "new_address": new_address}, result)


@function_tool
def issue_refund(ctx: RunContextWrapper[OrderDesk], order_id: str, amount: float, reason: str) -> dict:
    """Refund money for an order to the original payment method."""
    desk = ctx.context
    order = desk.get(order_id)
    if order is None:
        result = {"error": f"order {order_id} not found for this customer"}
    elif order["status"] not in ("delivered", "partially_refunded"):
        result = {"error": f"order is {order['status']}; refunds are only possible after delivery"}
    elif amount <= 0 or amount > order["total"] - order.get("refunded", 0.0):
        result = {"error": f"amount must be between 0 and the refundable balance "
                           f"({round(order['total'] - order.get('refunded', 0.0), 2)})"}
    else:
        result = desk.new_refund(order, amount, reason)
    return desk.log("issue_refund", {"order_id": order_id, "amount": amount, "reason": reason}, result)


@function_tool
def refund_status(ctx: RunContextWrapper[OrderDesk], order_id: str) -> list[dict]:
    """Show refunds issued for an order."""
    desk = ctx.context
    result = [r for r in desk.refunds if r["order_id"] == order_id.upper()]
    order = desk.get(order_id)
    if order:
        result += order.get("past_refunds", [])
    return desk.log("refund_status", {"order_id": order_id}, {"refunds": result})["refunds"]
