import math


class ParkingBillingEngine:
    def __init__(self, free_minutes: int = 15, first_hour_rate: float = 10.0, hourly_rate: float = 5.0, daily_cap: float = 50.0, night_start_hour: int = 22, night_end_hour: int = 6, night_discount: float = 1.0):
        self.free_minutes = free_minutes
        self.first_hour_rate = float(first_hour_rate)
        self.hourly_rate = float(hourly_rate)
        self.daily_cap = float(daily_cap)
        self.night_start_hour = night_start_hour
        self.night_end_hour = night_end_hour
        self.night_discount = float(night_discount)
        self._active: dict[str, float] = {}

    def enter_plate(self, plate: str, ts: float) -> None:
        if plate in self._active:
            raise ValueError("vehicle already inside")
        self._active[plate] = float(ts)

    def _is_night(self, ts: float) -> bool:
        h = (int(ts) // 3600) % 24
        s, e = self.night_start_hour, self.night_end_hour
        if s <= e:
            return s <= h < e
        return h >= s or h < e

    def exit_plate(self, plate: str, ts: float) -> float:
        if plate not in self._active:
            raise ValueError("vehicle not in parking")
        t0 = self._active[plate]
        if ts < t0:
            raise ValueError("exit before enter")
        del self._active[plate]
        dur_min = (ts - t0) / 60.0
        if dur_min <= self.free_minutes:
            raw = 0.0
        else:
            extra_hours = max(0, math.ceil((dur_min - 60.0) / 60.0 - 1e-12))
            raw = self.first_hour_rate + extra_hours * self.hourly_rate
        if ts - t0 <= 24 * 3600 and raw > self.daily_cap:
            raw = self.daily_cap
        if self._is_night(t0):
            raw = raw * self.night_discount
        return round(raw, 2)
