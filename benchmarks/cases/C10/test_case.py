class FakeOrder:
    def __init__(self):
        self.calls = []
        self.cancelled = []

    def create_order(self, order_id, user_id, amount):
        self.calls.append("create")
        self.created = order_id

    def cancel_order(self, order_id):
        self.calls.append("cancel")
        self.cancelled.append(order_id)


class FakeInv:
    def __init__(self, fail=False):
        self.fail = fail
        self.released = []
        self.calls = []

    def reserve(self, order_id, sku, qty):
        self.calls.append("reserve")
        if self.fail:
            raise ValueError("库存不足")

    def release(self, order_id, sku, qty):
        self.calls.append("release")
        self.released.append(order_id)


class FakePoints:
    def __init__(self, fail=False):
        self.fail = fail

    def deduct(self, user_id, points, order_id):
        if self.fail:
            raise RuntimeError("积分服务异常")
        self.deducted = points

    def refund(self, user_id, points, order_id):
        pass


def req():
    return {"order_id": "ORD-1", "user_id": "U1", "sku": "SKU-A", "qty": 2, "amount": 199.0, "points": 50}


def test_all_success():
    from solution import SagaCoordinator
    o, inv, p = FakeOrder(), FakeInv(), FakePoints()
    c = SagaCoordinator(order_client=o, inventory_client=inv, points_client=p)
    r = c.execute_order(req())
    assert r["status"] == "COMPLETED"
    assert o.calls == ["create"] and inv.released == []
    assert c.query_compensation_logs() == []


def test_inventory_insufficient_no_dirty_write():
    from solution import SagaCoordinator
    o, inv, p = FakeOrder(), FakeInv(fail=True), FakePoints()
    c = SagaCoordinator(order_client=o, inventory_client=inv, points_client=p)
    r = c.execute_order(req())
    assert r["status"] == "COMPENSATED"
    assert o.cancelled == ["ORD-1"]
    assert inv.released == [], "inventory reserve failed so release must NOT be called"
    logs = c.query_compensation_logs()
    assert len(logs) >= 1 and logs[0]["action"] == "cancel_order"


def test_points_failure_releases_reserved_stock_in_reverse_order():
    from solution import SagaCoordinator
    o, inv, p = FakeOrder(), FakeInv(fail=False), FakePoints(fail=True)
    c = SagaCoordinator(order_client=o, inventory_client=inv, points_client=p)
    r = c.execute_order(req())
    assert r["status"] == "COMPENSATED"
    assert inv.released == ["ORD-1"], "reserved stock must be released on points failure"
    assert o.cancelled == ["ORD-1"]
    actions = [x["action"] for x in c.query_compensation_logs()]
    assert "release_stock" in actions and "cancel_order" in actions
    assert actions.index("release_stock") < actions.index("cancel_order")
