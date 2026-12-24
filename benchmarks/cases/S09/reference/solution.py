import heapq
import itertools
import time


class PriorityTaskQueue:
    def __init__(self):
        self._heap: list = []
        self._seq = itertools.count()

    def push(self, task_id: str, priority: float, payload=None, delay_seconds: float = 0.0, now: float | None = None) -> None:
        base = time.time() if now is None else float(now)
        ready_ts = base + float(delay_seconds)
        seq = next(self._seq)
        heapq.heappush(self._heap, (ready_ts, -float(priority), seq, task_id, payload))

    def _due(self, now: float | None) -> list:
        ts = time.time() if now is None else float(now)
        due = [item for item in self._heap if item[0] <= ts]
        due.sort(key=lambda x: (x[1], x[2]))
        return due

    def pop(self, now: float | None = None):
        due = self._due(now)
        if not due:
            return None
        chosen = due[0]
        self._heap.remove(chosen)
        heapq.heapify(self._heap)
        return (chosen[3], chosen[4])

    def peek_ready(self, now: float | None = None):
        due = self._due(now)
        if not due:
            return None
        return (due[0][3], due[0][4])

    def __len__(self) -> int:
        return len(self._heap)
