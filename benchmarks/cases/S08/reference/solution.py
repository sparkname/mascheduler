import hashlib
import math


class BloomFilter:
    def __init__(self, capacity: int, error_rate: float = 0.01):
        n = max(1, int(capacity))
        p = min(max(float(error_rate), 1e-6), 0.99)
        self.m = max(64, int(math.ceil(-n * math.log(p) / (math.log(2) ** 2))))
        self.k = max(1, int(round(-math.log(p) / math.log(2))))
        self.bits = bytearray(self.m)
        self.count = 0

    def _positions(self, item):
        data = (item if isinstance(item, str) else repr(item)).encode("utf-8")
        d1 = hashlib.sha256(data).digest()
        d2 = hashlib.md5(data).digest()
        h1 = int.from_bytes(d1[:8], "big")
        h2 = int.from_bytes(d2[:8], "big") or 0x9E3779B97F4A7C15
        for i in range(self.k):
            yield (h1 + i * h2) % self.m

    def add(self, item) -> None:
        for pos in self._positions(item):
            self.bits[pos] = 1
        self.count += 1

    def might_contain(self, item) -> bool:
        return all(self.bits[pos] for pos in self._positions(item))

    def estimated_false_positive_rate(self) -> float:
        if self.count == 0:
            return 0.0
        est = (1.0 - math.exp(-self.k * self.count / self.m)) ** self.k
        return max(0.0, min(1.0, est))
