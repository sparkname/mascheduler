import time
from solution import LRUCache


def test_lru_eviction_order():
    c = LRUCache(2)
    c.put("a", 1)
    c.put("b", 2)
    c.put("c", 3)
    assert c.get("a") is None
    assert c.get("b") == 2
    assert c.get("c") == 3


def test_get_refreshes_recency_and_default():
    c = LRUCache(2)
    c.put(1, "one")
    c.put(2, "two")
    assert c.get(1) == "one"
    c.put(3, "three")
    assert c.get(2, default=-1) == -1
    assert c.get(1) == "one"
    assert c.get(3) == "three"


def test_put_update_and_delete():
    c = LRUCache(3)
    assert c.delete("missing") is False
    c.put("x", 10)
    c.put("x", 20, ttl=None)
    assert c.get("x") == 20
    assert len(c) == 1
    assert c.delete("x") is True
    assert c.get("x", "gone") == "gone"
    assert len(c) == 0


def test_ttl_expiry_and_non_expiry():
    c = LRUCache(5)
    c.put("short", "v", ttl=0.05)
    c.put("forever", "v2", ttl=None)
    assert c.get("short") == "v"
    time.sleep(0.08)
    assert c.get("short", "expired") == "expired"
    assert c.get("forever") == "v2"
    assert len(c) == 1


def test_invalid_capacity():
    for bad in (0, -1):
        try:
            LRUCache(bad)
            raise AssertionError("expected ValueError for non-positive capacity")
        except ValueError:
            pass
