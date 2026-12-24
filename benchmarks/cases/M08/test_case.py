import pytest
from solution import ParkingBillingEngine

BASE = 1735689600  # 2025-01-01 00:00:00 UTC


def test_free_period_and_tiered_rates():
    e = ParkingBillingEngine(free_minutes=15, first_hour_rate=10.0, hourly_rate=5.0, daily_cap=50.0)
    e.enter_plate("A", BASE + 13 * 3600)
    assert e.exit_plate("A", BASE + 13 * 3600 + 15 * 60) == 0.0
    e.enter_plate("B", BASE + 13 * 3600)
    assert e.exit_plate("B", BASE + 13 * 3600 + 30 * 60) == 10.0
    e.enter_plate("C", BASE + 13 * 3600)
    assert e.exit_plate("C", BASE + 13 * 3600 + 90 * 60) == 15.0
    e.enter_plate("D", BASE + 13 * 3600)
    assert e.exit_plate("D", BASE + 13 * 3600 + 61 * 60) == 15.0


def test_daily_cap():
    e = ParkingBillingEngine(free_minutes=0, first_hour_rate=20.0, hourly_rate=10.0, daily_cap=45.0)
    e.enter_plate("CAP", BASE + 3600 * 5)
    assert e.exit_plate("CAP", BASE + 3600 * 10) == 45.0


def test_unregistered_and_repeat_exit():
    e = ParkingBillingEngine()
    with pytest.raises(ValueError):
        e.exit_plate("NOPE", BASE + 100)
    e.enter_plate("P1", BASE)
    e.exit_plate("P1", BASE + 1200)
    with pytest.raises(ValueError):
        e.exit_plate("P1", BASE + 1300)


def test_night_discount_config():
    e = ParkingBillingEngine(free_minutes=0, first_hour_rate=10.0, hourly_rate=5.0, daily_cap=100.0, night_discount=0.5)
    ts_enter = BASE + 23 * 3600  # UTC hour 23, inside [22, 6)
    e.enter_plate("NIGHT", ts_enter)
    assert e.exit_plate("NIGHT", ts_enter + 30 * 60) == 5.0
