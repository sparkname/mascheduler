from concurrent.futures import ThreadPoolExecutor
from solution import SeckillService


def test_high_concurrency_no_oversell():
    s = SeckillService()
    aid = s.create_activity("限量手机", stock=12, limit_per_user=1)

    def rush(i):
        try:
            return s.seckill(f"user_{i}", aid, 1)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=24) as ex:
        res = list(ex.map(rush, range(80)))
    ok_ids = [x for x in res if x is not None]
    assert len(ok_ids) == 12
    assert len(set(ok_ids)) == 12
    st = s.get_status(aid)
    assert st == {"stock": 12, "sold": 12, "remaining": 0, "sold_out": True}
    for i in range(80, 100):
        try:
            s.seckill(f"late_{i}", aid, 1)
            raise AssertionError("sold out must raise")
        except ValueError:
            pass


def test_per_user_limit_and_status():
    s = SeckillService()
    aid = s.create_activity("券", stock=10, limit_per_user=1)
    s.seckill("vip", aid, 1)
    try:
        s.seckill("vip", aid, 1)
        raise AssertionError("duplicate user must fail")
    except ValueError:
        pass
    assert s.get_status(aid)["remaining"] == 9
    assert s.get_status(aid)["sold_out"] is False


def test_bulk_qty_limit():
    s = SeckillService()
    aid = s.create_activity("套装", stock=10, limit_per_user=2)
    s.seckill("a", aid, 2)
    try:
        s.seckill("a", aid, 1)
        raise AssertionError("user qty limit exceeded")
    except ValueError:
        pass
