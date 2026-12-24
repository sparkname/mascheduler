class MeetingRoomService:
    def __init__(self):
        self._rooms: set[str] = set()
        self._bookings: dict[int, dict] = {}
        self._next = 1

    def add_room(self, room_id: str) -> None:
        self._rooms.add(room_id)

    def book(self, room_id: str, user_id: str, start_ts: float, end_ts: float) -> int:
        if room_id not in self._rooms:
            raise ValueError("room not found")
        if start_ts >= end_ts:
            raise ValueError("start_ts must be < end_ts")
        for b in self._bookings.values():
            if b["room_id"] == room_id and not b["cancelled"]:
                if start_ts < b["end_ts"] and b["start_ts"] < end_ts:
                    raise ValueError("time overlap")
        bid = self._next
        self._next += 1
        self._bookings[bid] = {"room_id": room_id, "user_id": user_id, "start_ts": start_ts, "end_ts": end_ts, "cancelled": False}
        return bid

    def cancel(self, booking_id: int) -> bool:
        b = self._bookings.get(booking_id)
        if b is None or b["cancelled"]:
            return False
        b["cancelled"] = True
        return True

    def free_slots(self, room_id: str, day_start_ts: float, day_end_ts: float) -> list[tuple[int, int]]:
        if room_id not in self._rooms:
            raise ValueError("room not found")
        busy = sorted(
            [(max(day_start_ts, b["start_ts"]), min(day_end_ts, b["end_ts"])) for b in self._bookings.values() if b["room_id"] == room_id and not b["cancelled"] and b["end_ts"] > day_start_ts and b["start_ts"] < day_end_ts],
            key=lambda x: x[0],
        )
        merged: list[list[float]] = []
        for s, e in busy:
            if merged and s <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        free = []
        cur = day_start_ts
        for s, e in merged:
            if s > cur:
                free.append((int(cur), int(s)))
            cur = max(cur, e)
        if cur < day_end_ts:
            free.append((int(cur), int(day_end_ts)))
        return free
