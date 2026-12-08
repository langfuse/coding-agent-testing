from brightcart.store import OrderDesk, customers


def test_every_customer_has_orders():
    for customer_id in customers():
        assert OrderDesk.for_customer(customer_id).orders


def test_desk_copies_are_isolated():
    customer_id = customers()[0]
    first = OrderDesk.for_customer(customer_id)
    order_id = next(iter(first.orders))
    first.orders[order_id]["status"] = "cancelled"
    assert OrderDesk.for_customer(customer_id).orders[order_id]["status"] != "cancelled"
