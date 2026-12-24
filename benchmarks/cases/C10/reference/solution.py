import time


class _DefaultOrder:
    def __init__(self):
        self.orders = {}

    def create_order(self, order_id, user_id, amount):
        self.orders[order_id] = {"user_id": user_id, "amount": amount, "cancelled": False}

    def cancel_order(self, order_id):
        if order_id in self.orders:
            self.orders[order_id]["cancelled"] = True


class _DefaultInv:
    def __init__(self):
        self.reserved = {}

    def reserve(self, order_id, sku, qty):
        self.reserved[order_id] = (sku, qty)

    def release(self, order_id, sku, qty):
        self.reserved.pop(order_id, None)


class _DefaultPoints:
    def __init__(self):
        self.deducted = {}

    def deduct(self, user_id, points, order_id):
        self.deducted[order_id] = (user_id, points)

    def refund(self, user_id, points, order_id):
        self.deducted.pop(order_id, None)


class SagaCoordinator:
    def __init__(self, order_client=None, inventory_client=None, points_client=None):
        self.order_client = order_client or _DefaultOrder()
        self.inventory_client = inventory_client or _DefaultInv()
        self.points_client = points_client or _DefaultPoints()
        self._logs: list[dict] = []

    def _log_comp(self, order_id: str, action: str) -> None:
        self._logs.append({"order_id": order_id, "action": action, "timestamp": time.time()})

    def execute_order(self, order_req: dict) -> dict:
        oid = order_req["order_id"]
        uid = order_req["user_id"]
        sku = order_req["sku"]
        qty = order_req["qty"]
        amount = order_req["amount"]
        pts = order_req["points"]
        step1 = False
        step2 = False
        try:
            self.order_client.create_order(oid, uid, amount)
            step1 = True
            self.inventory_client.reserve(oid, sku, qty)
            step2 = True
            self.points_client.deduct(uid, pts, oid)
            return {"order_id": oid, "status": "COMPLETED"}
        except Exception as exc:
            if step2:
                try:
                    self.inventory_client.release(oid, sku, qty)
                    self._log_comp(oid, "release_stock")
                except Exception:
                    pass
            if step1:
                try:
                    self.order_client.cancel_order(oid)
                    self._log_comp(oid, "cancel_order")
                except Exception:
                    pass
            return {"order_id": oid, "status": "COMPENSATED", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}

    def query_compensation_logs(self) -> list[dict]:
        return list(self._logs)
