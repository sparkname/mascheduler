from solution import CouponService


def test_full_reduce_threshold_and_once():
    s = CouponService()
    tid = s.create_template("full_reduce", 20.0, min_amount=100.0, total_count=10, per_user_limit=2)
    cid = s.claim("alice", tid, now=1000.0)
    for bad_amount in (99.99, 50.0):
        try:
            s.redeem("alice", cid, bad_amount, now=1001.0)
            raise AssertionError("below threshold must fail")
        except ValueError:
            pass
    assert s.redeem("alice", cid, 120.0, now=1002.0) == 20.0
    try:
        s.redeem("alice", cid, 120.0, now=1003.0)
        raise AssertionError("second redeem must fail")
    except ValueError:
        pass


def test_discount_rate_and_wrong_owner():
    s = CouponService()
    tid = s.create_template("discount", 0.8, min_amount=50.0, total_count=5, per_user_limit=1)
    cid = s.claim("u1", tid, now=0.0)
    try:
        s.redeem("u2", cid, 200.0, now=1.0)
        raise AssertionError("wrong user must fail")
    except ValueError:
        pass
    assert abs(s.redeem("u1", cid, 200.0, now=2.0) - 40.0) < 1e-6


def test_stock_and_per_user_limits():
    s = CouponService()
    tid = s.create_template("full_reduce", 5.0, total_count=3, per_user_limit=2)
    s.claim("a", tid)
    s.claim("a", tid)
    try:
        s.claim("a", tid)
        raise AssertionError("over per_user_limit")
    except ValueError:
        pass
    s.claim("b", tid)
    try:
        s.claim("c", tid)
        raise AssertionError("over total_count")
    except ValueError:
        pass


def test_expiry_rejected():
    s = CouponService()
    tid = s.create_template("full_reduce", 10.0, valid_days=7, total_count=5, per_user_limit=1)
    cid = s.claim("u", tid, now=100.0)
    try:
        s.redeem("u", cid, 50.0, now=100.0 + 8 * 86400)
        raise AssertionError("expired coupon must fail")
    except ValueError:
        pass
