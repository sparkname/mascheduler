from solution import PriorityTaskQueue


def test_priority_and_fifo():
    q = PriorityTaskQueue()
    q.push("low1", 1, "L1", now=100)
    q.push("high1", 5, "H1", now=101)
    q.push("low2", 1, "L2", now=102)
    q.push("mid1", 3, "M1", now=103)
    q.push("high2", 5, "H2", now=104)
    assert q.pop(now=105) == ("high1", "H1")
    assert q.pop(now=105) == ("high2", "H2")
    assert q.pop(now=105) == ("mid1", "M1")
    assert q.peek_ready(now=105) == ("low1", "L1")
    assert q.pop(now=105) == ("low1", "L1")
    assert q.pop(now=105) == ("low2", "L2")
    assert q.pop(now=105) is None


def test_delayed_tasks_do_not_block_ready():
    q = PriorityTaskQueue()
    q.push("future-high", 99, payload="later", delay_seconds=50.0, now=100.0)
    q.push("ready-low", 1, payload="now", delay_seconds=0.0, now=100.0)
    assert len(q) == 2
    assert q.peek_ready(now=120.0) == ("ready-low", "now")
    assert q.pop(now=120.0) == ("ready-low", "now")
    assert q.pop(now=149.9) is None
    assert len(q) == 1
    assert q.pop(now=150.0) == ("future-high", "later")
    assert len(q) == 0
    assert q.pop(now=200.0) is None
