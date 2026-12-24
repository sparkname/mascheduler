import pytest
from solution import BankService


def test_deposit_withdraw_and_transfer():
    b = BankService(":memory:")
    a = b.open_account("A", 100.0)
    c = b.open_account("B", 50.0)
    assert b.deposit(a, 20.0) == 120.0
    assert b.withdraw(a, 30.0) == 90.0
    tx = b.transfer(a, c, 40.0)
    assert isinstance(tx, int)
    assert b.get_balance(a) == 50.0 and b.get_balance(c) == 90.0
    rows = b.query_transactions(a)
    assert any(r["amount"] == 40.0 or abs(r["amount"] - 40.0) < 1e-6 for r in rows)


def test_insufficient_transfer_full_rollback_no_partial_log():
    b = BankService(":memory:")
    a = b.open_account("A", 100.0)
    c = b.open_account("B", 10.0)
    tx_before = len(b.query_transactions(a))
    for bad_from, bad_to, amt in [(a, c, 500.0), (a, c, 0), (c, a, -10), (999999, a, 10), (a, a, 20)]:
        with pytest.raises(ValueError):
            b.transfer(bad_from, bad_to, amt)
        assert b.get_balance(a) == 100.0
        assert b.get_balance(c) == 10.0
        assert len(b.query_transactions(a)) == tx_before
        assert len(b.query_transactions(c)) == 0


def test_concurrent_transfers_non_negative():
    from concurrent.futures import ThreadPoolExecutor
    b = BankService(":memory:")
    a = b.open_account("A", 100.0)
    c = b.open_account("B", 100.0)

    def go(i):
        try:
            if i % 2 == 0:
                b.transfer(a, c, 15.0)
            else:
                b.transfer(c, a, 15.0)
        except ValueError:
            pass

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(go, range(80)))
    assert b.get_balance(a) >= 0 and b.get_balance(c) >= 0
    assert abs((b.get_balance(a) + b.get_balance(c)) - 200.0) < 1e-6
