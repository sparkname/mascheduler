import time
from collections import OrderedDict


class LRUCache:
    def __init__(self, capacity: int):
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self.capacity = int(capacity)
        self._store: OrderedDict = OrderedDict()

    def _expired(self, expire_at) -> bool:
        return expire_at is not None and time.monotonic() >= expire_at

    def get(self, key, default=None):
        item = self._store.get(key)
        if item is None:
            return default
        value, expire_at = item
        if self._expired(expire_at):
            del self._store[key]
            return default
        self._store.move_to_end(key)
        return value

    def put(self, key, value, ttl=None) -> None:
        expire_at = None if ttl is None else time.monotonic() + float(ttl)
        self._store[key] = (value, expire_at)
        self._store.move_to_end(key)
        while len(self._store) > self.capacity:
            self._store.popitem(last=False)

    def delete(self, key) -> bool:
        if key in self._store:
            del self._store[key]
            return True
        return False

    def __len__(self) -> int:
        expired_keys = [k for k, (_, exp) in self._store.items() if self._expired(exp)]
        for k in expired_keys:
            del self._store[k]
        return len(self._store)
