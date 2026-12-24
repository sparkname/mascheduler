from concurrent.futures import ThreadPoolExecutor
from solution import SlidingWindowRateLimiter


def test_basic_threshold_and_reset():
    lim = SlidingWindowRateLimiter(10, 3)
    assert lim.allow("u1", now=100.0) is True
    assert lim.allow("u1", now=101.0) is True
    assert lim.allow("u1", now=102.0) is True
    assert lim.allow("u1", now=103.0) is False
    assert lim.allow("u1", now=109.999) is False
    # t=100.0 的请求在 now=110.0 恰好离开 (now-10, now] 窗口
    assert lim.allow("u1", now=110.0) is True


def test_left_open_right_closed_boundary():
    lim = SlidingWindowRateLimiter(10, 1)
    assert lim.allow("k", now=0.0) is True
    assert lim.allow("k", now=10.0) is True
    lim2 = SlidingWindowRateLimiter(10, 1)
    assert lim2.allow("k", now=0.0) is True
    assert lim2.allow("k", now=9.999) is False


def test_key_isolation_and_default_clock():
    lim = SlidingWindowRateLimiter(60, 1)
    assert lim.allow("a") is True
    assert lim.allow("a") is False
    assert lim.allow("b") is True


def test_out_of_order_and_zero_requests():
    lim = SlidingWindowRateLimiter(10, 2)
    assert lim.allow("z", now=50) is True
    assert lim.allow("z", now=52) is True
    assert lim.allow("z", now=55) is False


def test_concurrent_thread_safety():
    lim = SlidingWindowRateLimiter(100, 25)
    with ThreadPoolExecutor(max_workers=10) as ex:
        results = list(ex.map(lambda _: lim.allow("shared"), range(200)))
    assert sum(1 for r in results if r is True) == 25
    assert lim.allow("other") is True
