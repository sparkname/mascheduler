import threading
import time


class Leaderboard:
    def __init__(self):
        self._lock = threading.Lock()
        self._scores: dict[str, float] = {}
        self._reached: dict[str, float] = {}

    def update_score(self, user_id: str, delta: float, ts: float | None = None) -> float:
        t = time.time() if ts is None else float(ts)
        with self._lock:
            old = self._scores.get(user_id, 0.0)
            new = old + delta
            self._scores[user_id] = new
            if user_id not in self._reached or new != old:
                self._reached[user_id] = t
            return new

    def _sorted(self) -> list[tuple[str, float]]:
        items = list(self._scores.items())
        items.sort(key=lambda kv: (-kv[1], self._reached[kv[0]], kv[0]))
        return items

    def top_k(self, k: int) -> list[tuple[str, float]]:
        if k <= 0:
            return []
        with self._lock:
            return self._sorted()[:k]

    def rank(self, user_id: str) -> int | None:
        with self._lock:
            for i, (uid, _s) in enumerate(self._sorted(), start=1):
                if uid == user_id:
                    return i
            return None

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._scores)
