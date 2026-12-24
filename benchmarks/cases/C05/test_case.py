import pytest
from solution import MallService


def test_full_flow_and_idempotent_callback():
    m = MallService()
    m.add_product("sku1", 10, 50.0)
    m.add_product("sku2", 5, 20.0)
    oid = m.checkout("u1", [{"product_id": "sku1", "qty": 2}, {"product_id": "sku2", "qty": 1}])
    assert m.get_order(oid)["status"] == "PENDING_PAYMENT"
    assert abs(m.get_order(oid)["total_amount"] - 120.0) < 1e-6
    r1 = m.pay_callback(oid, "cb-key-1", success=True)
    r2 = m.pay_callback(oid, "cb-key-1", success=True)
    r3 = m.pay_callback(oid, "cb-key-different", success=True)
    assert r1["processed"] is True and r1["status"] == "PAID"
    assert r2["processed"] is False and r3["processed"] is False
    assert m.get_order(oid)["status"] == "PAID"
    m.ship_order(oid)
    assert m.get_order(oid)["status"] == "SHIPPED"
    m.complete_order(oid)
    assert m.get_order(oid)["status"] == "COMPLETED"


def test_shipped_cannot_refund_directly():
    m = MallService()
    m.add_product("s", 5, 30.0)
    oid = m.checkout("u", [{"product_id": "s", "qty": 1}])
    m.pay_callback(oid, "k1")
    m.ship_order(oid)
    with pytest.raises(ValueError):
        m.refund(oid)
    assert m.get_order(oid)["status"] == "SHIPPED"


def test_refund_restores_stock_and_no_double_refund():
    m = MallService()
    m.add_product("p", 4, 25.0)
    oid = m.checkout("u", [{"product_id": "p", "qty": 3}])
    assert m.get_stock("p") == 1
    m.pay_callback(oid, "k")
    r = m.refund(oid)
    assert r["status"] == "REFUNDED"
    assert m.get_stock("p") == 4
    with pytest.raises(ValueError):
        m.refund(oid)
    assert m.get_stock("p") == 4


def test_atomic_checkout_insufficient_stock():
    m = MallService()
    m.add_product("a", 5, 10.0)
    m.add_product("b", 1, 10.0)
    with pytest.raises(ValueError):
        m.checkout("u", [{"product_id": "a", "qty": 2}, {"product_id": "b", "qty": 5}])
    assert m.get_stock("a") == 5
