import threading


class SeckillService:
    def __init__(self):
        self._lock = threading.Lock()
        self._acts: dict[int, dict] = {}
        self._next_act = 1
        self._next_order = 1

    def create_activity(self, product_name: str, stock: int, limit_per_user: int = 1) -> int:
        if stock < 0 or limit_per_user <= 0:
            raise ValueError("invalid stock or limit")
        with self._lock:
            aid = self._next_act
            self._next_act += 1
            self._acts[aid] = {"name": product_name, "stock": int(stock), "sold": 0, "limit": int(limit_per_user), "bought": {}}
            return aid

    def seckill(self, user_id: str, activity_id: int, qty: int = 1) -> int:
        if qty <= 0:
            raise ValueError("qty must be positive")
        with self._lock:
            a = self._acts.get(activity_id)
            if a is None:
                raise ValueError("activity not found")
            if a["stock"] - a["sold"] < qty:
                raise ValueError("sold out")
            bought = a["bought"].get(user_id, 0)
            if bought + qty > a["limit"]:
                raise ValueError("per-user limit exceeded")
            a["sold"] += qty
            a["bought"][user_id] = bought + qty
            oid = self._next_order
            self._next_order += 1
            return oid

    def get_status(self, activity_id: int) -> dict:
        with self._lock:
            a = self._acts.get(activity_id)
            if a is None:
                raise ValueError("activity not found")
            remaining = a["stock"] - a["sold"]
            return {"stock": a["stock"], "sold": a["sold"], "remaining": remaining, "sold_out": remaining == 0}
