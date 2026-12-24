from collections import defaultdict
from datetime import datetime, timedelta, timezone


def _hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


class AttendanceService:
    def __init__(self, work_start: str = "09:00", work_end: str = "18:00", flex_minutes: int = 15):
        self.start_min = _hm(work_start)
        self.end_min = _hm(work_end)
        self.flex = int(flex_minutes)
        self._records: dict[str, list[float]] = defaultdict(list)

    def add_record(self, emp_id: str, ts: float) -> None:
        self._records[emp_id].append(float(ts))

    def summarize_month(self, emp_id: str, year_month: str) -> dict:
        groups: dict = defaultdict(list)
        for t in self._records.get(emp_id, []):
            dt = datetime.fromtimestamp(t, tz=timezone.utc)
            d = dt.date()
            if dt.hour < 6:
                d = d - timedelta(days=1)
            groups[d].append(t)
        work_days = late = early = missing = 0
        overtime = 0.0
        for d, ts_list in groups.items():
            if d.strftime("%Y-%m") != year_month:
                continue
            ts_sorted = sorted(ts_list)
            if len(ts_sorted) < 2:
                missing += 1
                continue
            work_days += 1
            first, last = ts_sorted[0], ts_sorted[-1]
            fdt = datetime.fromtimestamp(first, tz=timezone.utc)
            ldt = datetime.fromtimestamp(last, tz=timezone.utc)
            fmin = fdt.hour * 60 + fdt.minute
            lmin = ldt.hour * 60 + ldt.minute
            if fmin > self.start_min + self.flex:
                late += 1
            if lmin < self.end_min:
                early += 1
            wh, wm = divmod(self.end_min, 60)
            work_end_ts = datetime(d.year, d.month, d.day, wh, wm, tzinfo=timezone.utc).timestamp()
            overtime += max(0.0, (last - work_end_ts) / 3600.0)
        return {
            "work_days": work_days,
            "late_count": late,
            "early_leave_count": early,
            "missing_days": missing,
            "overtime_hours": round(overtime, 2),
        }
