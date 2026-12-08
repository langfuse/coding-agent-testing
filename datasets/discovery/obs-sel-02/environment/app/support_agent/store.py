"""Order data and the side effects of support actions.

Each chat session works on its own copy of the order data, so actions taken in
one conversation (refunds, returns, address changes) never leak into another.
"""

import copy
import json
import uuid
from datetime import date
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data" / "orders.json"
_ORDERS = json.loads(DATA.read_text())


class OrderStore:
    def __init__(self, customer_id: str):
        self.customer_id = customer_id
        self.orders = {o["order_id"]: o for o in copy.deepcopy(_ORDERS) if o["customer_id"] == customer_id}
        self.actions: list[dict] = []

    def customer(self) -> dict:
        for order in _ORDERS:
            if order["customer_id"] == self.customer_id:
                return order["customer"]
        raise KeyError(self.customer_id)

    def get(self, order_id: str) -> dict | None:
        return self.orders.get(order_id.strip().upper().lstrip("#"))

    def record(self, kind: str, **details) -> dict:
        action = {"id": f"{kind[:3].upper()}-{uuid.uuid4().hex[:8]}", "type": kind, **details}
        self.actions.append(action)
        return action


def days_since(iso_day: str | None, today: str) -> int | None:
    if not iso_day:
        return None
    return (date.fromisoformat(today) - date.fromisoformat(iso_day[:10])).days
