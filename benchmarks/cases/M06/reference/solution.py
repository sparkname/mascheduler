import time


class CouponService:
    def __init__(self):
        self._templates: dict[int, dict] = {}
        self._coupons: dict[int, dict] = {}
        self._next_tid = 1
        self._next_cid = 1

    def create_template(self, kind: str, value: float, min_amount: float = 0.0, valid_days: float = 7, total_count: int = 100, per_user_limit: int = 1, start_ts: float | None = None) -> int:
        if kind not in ("full_reduce", "discount"):
            raise ValueError("kind must be full_reduce or discount")
        tid = self._next_tid
        self._next_tid += 1
        self._templates[tid] = {
            "kind": kind, "value": float(value), "min_amount": float(min_amount),
            "valid_days": float(valid_days), "total_count": int(total_count),
            "per_user_limit": int(per_user_limit), "start_ts": start_ts, "claimed": 0,
        }
        return tid

    def claim(self, user_id: str, template_id: int, now: float | None = None) -> int:
        t = self._templates.get(template_id)
        if t is None:
            raise ValueError("template not found")
        ts = time.time() if now is None else float(now)
        if t["start_ts"] is not None and ts < t["start_ts"]:
            raise ValueError("claim not started")
        if t["claimed"] >= t["total_count"]:
            raise ValueError("template out of stock")
        user_cnt = sum(1 for c in self._coupons.values() if c["template_id"] == template_id and c["user_id"] == user_id)
        if user_cnt >= t["per_user_limit"]:
            raise ValueError("per-user limit exceeded")
        cid = self._next_cid
        self._next_cid += 1
        self._coupons[cid] = {"user_id": user_id, "template_id": template_id, "claim_ts": ts, "used": False}
        t["claimed"] += 1
        return cid

    def redeem(self, user_id: str, coupon_id: int, order_amount: float, now: float | None = None) -> float:
        c = self._coupons.get(coupon_id)
        if c is None or c["user_id"] != user_id:
            raise ValueError("coupon not found for user")
        if c["used"]:
            raise ValueError("coupon already used")
        ts = time.time() if now is None else float(now)
        t = self._templates[c["template_id"]]
        if ts > c["claim_ts"] + t["valid_days"] * 86400:
            raise ValueError("coupon expired")
        if order_amount < t["min_amount"]:
            raise ValueError("order below minimum amount")
        if t["kind"] == "full_reduce":
            disc = min(t["value"], order_amount)
        else:
            disc = order_amount * (1.0 - t["value"])
        c["used"] = True
        return round(max(0.0, disc), 2)
