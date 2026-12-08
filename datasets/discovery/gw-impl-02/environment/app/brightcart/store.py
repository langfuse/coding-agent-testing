"""Order data plus a simulator for the side effects of assistant actions.

Every request gets a fresh copy of the data. Tool calls are recorded as events so
support can see what the assistant actually did, not just what it said.
"""

import copy
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path

_DATA = Path(__file__).resolve().parent.parent / "data" / "orders.json"
_ORDERS = json.loads(_DATA.read_text())


@dataclass
class OrderDesk:
    customer_id: str
    orders: dict = field(default_factory=dict)
    refunds: list = field(default_factory=list)
    events: list = field(default_factory=list)

    @classmethod
    def for_customer(cls, customer_id: str) -> "OrderDesk":
        mine = {o["order_id"]: o for o in copy.deepcopy(_ORDERS) if o["customer_id"] == customer_id}
        return cls(customer_id=customer_id, orders=mine)

    def get(self, order_id: str) -> dict | None:
        return self.orders.get(order_id.strip().upper().lstrip("#"))

    def log(self, tool: str, args: dict, result: dict) -> dict:
        self.events.append({"tool": tool, "args": args, "result": result})
        return result

    def new_refund(self, order: dict, amount: float, reason: str) -> dict:
        refund = {"refund_id": f"RF-{uuid.uuid4().hex[:8]}", "order_id": order["order_id"],
                  "amount": round(amount, 2), "reason": reason,
                  # Card refunds are confirmed by the processor asynchronously.
                  "status": "pending" if order["payment"]["method"] == "card" else "completed"}
        self.refunds.append(refund)
        order.setdefault("refunded", 0.0)
        order["refunded"] = round(order["refunded"] + amount, 2)
        return refund


def customers() -> list[str]:
    return sorted({o["customer_id"] for o in _ORDERS})
