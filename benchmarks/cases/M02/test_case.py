from concurrent.futures import ThreadPoolExecutor
from solution import OrderService


def test_atomic_stock_and_subtotal():
    s = OrderService(":memory:")
    pid = s.create_product("键盘", 99.99, 5)
    oid = s.place_order("u1", pid, 2)
    assert s.get_stock(pid) == 3
    info = s.get_order(oid)
    assert abs(info["amount"] - 199.98) < 1e-6 and info["status"] == "placed"


def test_insufficient_stock_raises_without_change():
    s = OrderService(":memory:")
    pid = s.create_product("鼠标", 50.0, 2)
    s.place_order("u1", pid, 2)
    try:
        s.place_order("u2", pid, 1)
        raise AssertionError("expected ValueError for oversell")
    except ValueError:
        pass
    assert s.get_stock(pid) == 0


def test_cancel_restores_stock_once():
    s = OrderService(":memory:")
    pid = s.create_product("显示器", 1000.0, 4)
    oid = s.place_order("u1", pid, 2)
    assert s.cancel_order(oid) is True
    assert s.get_stock(pid) == 4
    assert s.get_order(oid)["status"] == "cancelled"
    assert s.cancel_order(oid) is False
    assert s.get_stock(pid) == 4
    assert s.cancel_order(999999) is False


def test_concurrent_no_oversell():
    s = OrderService(":memory:")
    pid = s.create_product("抢购品", 10.0, 25)

    def buy(i):
        try:
            s.place_order(f"u{i}", pid, 1)
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=16) as ex:
        outcomes = list(ex.map(buy, range(100)))
    assert sum(1 for x in outcomes if x) == 25
    assert s.get_stock(pid) == 0
