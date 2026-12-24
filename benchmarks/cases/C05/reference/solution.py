import uuid


class MallService:
    def __init__(self):
        self._products: dict[str, dict] = {}
        self._orders: dict[str, dict] = {}
        self._idempotency_keys: set[str] = set()

    def add_product(self, product_id: str, stock: int, price: float) -> None:
        self._products[product_id] = {"stock": int(stock), "price": float(price)}

    def get_stock(self, product_id: str) -> int:
        return self._products[product_id]["stock"]

    def checkout(self, user_id: str, cart_items: list[dict]) -> str:
        if not cart_items:
            raise ValueError("empty cart")
        for it in cart_items:
            p = self._products.get(it["product_id"])
            if p is None or it["qty"] <= 0 or p["stock"] < it["qty"]:
                raise ValueError("insufficient stock or invalid item")
        oid = uuid.uuid4().hex
        total = 0.0
        items_copy = []
        for it in cart_items:
            p = self._products[it["product_id"]]
            p["stock"] -= it["qty"]
            total += p["price"] * it["qty"]
            items_copy.append({"product_id": it["product_id"], "qty": it["qty"]})
        self._orders[oid] = {"order_id": oid, "user_id": user_id, "status": "PENDING_PAYMENT", "total_amount": round(total, 2), "items": items_copy}
        return oid

    def get_order(self, order_id: str) -> dict:
        if order_id not in self._orders:
            raise ValueError("order not found")
        o = self._orders[order_id]
        return {"order_id": order_id, "status": o["status"], "total_amount": o["total_amount"]}

    def pay_callback(self, order_id: str, idempotency_key: str, success: bool = True) -> dict:
        if order_id not in self._orders:
            raise ValueError("order not found")
        o = self._orders[order_id]
        if idempotency_key in self._idempotency_keys:
            return {"processed": False, "status": o["status"]}
        self._idempotency_keys.add(idempotency_key)
        if success and o["status"] == "PENDING_PAYMENT":
            o["status"] = "PAID"
            return {"processed": True, "status": "PAID"}
        return {"processed": False, "status": o["status"]}

    def ship_order(self, order_id: str) -> None:
        o = self._orders[order_id]
        if o["status"] != "PAID":
            raise ValueError("only PAID can ship")
        o["status"] = "SHIPPED"

    def complete_order(self, order_id: str) -> None:
        o = self._orders[order_id]
        if o["status"] != "SHIPPED":
            raise ValueError("only SHIPPED can complete")
        o["status"] = "COMPLETED"

    def refund(self, order_id: str) -> dict:
        o = self._orders[order_id]
        if o["status"] != "PAID":
            raise ValueError("only PAID orders can be refunded directly")
        o["status"] = "REFUNDING"
        for it in o["items"]:
            self._products[it["product_id"]]["stock"] += it["qty"]
        o["status"] = "REFUNDED"
        return {"status": "REFUNDED", "refund_amount": o["total_amount"]}
