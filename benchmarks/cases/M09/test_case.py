from datetime import datetime, timezone
from solution import AttendanceService


def ts(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=timezone.utc).timestamp()


def test_normal_and_late_and_early():
    s = AttendanceService("09:00", "18:00", 15)
    # 正常日：08:50, 18:00
    s.add_record("E1", ts(2026, 5, 4, 8, 50))
    s.add_record("E1", ts(2026, 5, 4, 18, 0))
    # 迟到日：09:16 (>09:15 弹性)，18:30 (加班 0.5h)
    s.add_record("E1", ts(2026, 5, 5, 9, 16))
    s.add_record("E1", ts(2026, 5, 5, 18, 30))
    # 早退日：09:15 (边界等于弹性不算迟到)，17:00 (早退)
    s.add_record("E1", ts(2026, 5, 6, 9, 15))
    s.add_record("E1", ts(2026, 5, 6, 17, 0))
    r = s.summarize_month("E1", "2026-05")
    assert r["work_days"] == 3
    assert r["late_count"] == 1
    assert r["early_leave_count"] == 1
    assert r["missing_days"] == 0
    assert r["overtime_hours"] == 0.5


def test_cross_midnight_belongs_previous_day_and_missing():
    s = AttendanceService("09:00", "18:00", 15)
    # 5月6日 01:30 打卡归属 5月5日（与 5月5日 09:00 拼成 2 次打卡）
    s.add_record("E2", ts(2026, 5, 6, 1, 30))
    s.add_record("E2", ts(2026, 5, 5, 9, 0))
    # 5月7日 只有 1 次打卡 -> 缺卡 missing_days=1，work_days 不变
    s.add_record("E2", ts(2026, 5, 7, 9, 5))
    r = s.summarize_month("E2", "2026-05")
    assert r["work_days"] == 1
    assert r["missing_days"] == 1
    # 5月5日归属组中 first 为 09:00（不迟到），last 为次日 01:30（加班 7.5 小时 -> 判断 >= 7）
    assert r["late_count"] == 0


def test_month_isolation():
    s = AttendanceService()
    s.add_record("X", ts(2026, 4, 30, 9, 0))
    s.add_record("X", ts(2026, 4, 30, 18, 0))
    assert s.summarize_month("X", "2026-05")["work_days"] == 0
    assert s.summarize_month("X", "2026-04")["work_days"] == 1
