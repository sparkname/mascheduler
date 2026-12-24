import sqlite3
import threading
from datetime import datetime, timedelta, timezone


def _match_field(expr: str, val: int, lo: int, hi: int) -> bool:
    if expr == "*":
        return True
    if expr.startswith("*/"):
        step = int(expr[2:])
        return step > 0 and val % step == 0
    return int(expr) == val


def _validate_cron(expr: str) -> list[str]:
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError("cron must have 5 fields")
    ranges = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]
    for p, (lo, hi) in zip(parts, ranges):
        if p == "*":
            continue
        if p.startswith("*/"):
            st = p[2:]
            if not st.isdigit() or not (1 <= int(st) <= hi):
                raise ValueError("bad cron step")
        elif not p.isdigit() or not (lo <= int(p) <= hi):
            raise ValueError("bad cron field")
    return parts


def next_cron_time(cron_expr: str, after_ts: float) -> float:
    parts = _validate_cron(cron_expr)
    dt = datetime.fromtimestamp(after_ts, tz=timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(60 * 24 * 366 * 2):
        vals = (dt.minute, dt.hour, dt.day, dt.month, (dt.weekday() + 1) % 7)
        if all(_match_field(p, v, 0, 59) for p, v in zip(parts, vals)):
            return dt.timestamp()
        dt += timedelta(minutes=1)
    raise ValueError("no matching cron time found")


class SchedulerCore:
    def __init__(self, db_path: str = ":memory:"):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute("CREATE TABLE IF NOT EXISTS jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, job_key TEXT, cron TEXT, shard_total INTEGER)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS leases (job_id INTEGER, shard_id INTEGER, worker_id TEXT, expire_ts REAL, PRIMARY KEY(job_id, shard_id))")
            self._conn.execute("CREATE TABLE IF NOT EXISTS exec_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER, shard_id INTEGER, status TEXT, ts REAL)")

    def submit_job(self, job_key: str, cron_expr: str, shard_total: int = 1) -> int:
        _validate_cron(cron_expr)
        with self._lock, self._conn:
            cur = self._conn.execute("INSERT INTO jobs (job_key, cron, shard_total) VALUES (?, ?, ?)", (job_key, cron_expr, shard_total))
            return int(cur.lastrowid)

    def acquire_lease(self, job_id: int, shard_id: int, worker_id: str, now: float, lease_seconds: float = 30.0) -> bool:
        with self._lock, self._conn:
            r = self._conn.execute("SELECT worker_id, expire_ts FROM leases WHERE job_id = ? AND shard_id = ?", (job_id, shard_id)).fetchone()
            if r is not None and r["expire_ts"] > now and r["worker_id"] != worker_id:
                return False
            self._conn.execute(
                "INSERT INTO leases (job_id, shard_id, worker_id, expire_ts) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(job_id, shard_id) DO UPDATE SET worker_id = excluded.worker_id, expire_ts = excluded.expire_ts",
                (job_id, shard_id, worker_id, now + lease_seconds),
            )
            return True

    def release_lease(self, job_id: int, shard_id: int, worker_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM leases WHERE job_id = ? AND shard_id = ? AND worker_id = ?", (job_id, shard_id, worker_id))

    def record_execution(self, job_id: int, shard_id: int, status: str, ts: float, max_retries: int = 2, backoff_seconds: float = 10.0) -> dict:
        with self._lock, self._conn:
            cur = self._conn.execute("INSERT INTO exec_logs (job_id, shard_id, status, ts) VALUES (?, ?, ?, ?)", (job_id, shard_id, status, ts))
            log_id = int(cur.lastrowid)
            rows = self._conn.execute("SELECT status FROM exec_logs WHERE job_id = ? AND shard_id = ? ORDER BY id DESC", (job_id, shard_id)).fetchall()
            consec = 0
            for r in rows:
                if r["status"] == "failed":
                    consec += 1
                else:
                    break
            if status == "failed" and consec <= max_retries:
                return {"log_id": log_id, "retry_scheduled": True, "next_retry_ts": ts + backoff_seconds}
            return {"log_id": log_id, "retry_scheduled": False, "next_retry_ts": None}

    def query_logs(self, job_id: int, shard_id: int | None = None) -> list[dict]:
        with self._lock:
            if shard_id is None:
                rows = self._conn.execute("SELECT job_id, shard_id, status, ts FROM exec_logs WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()
            else:
                rows = self._conn.execute("SELECT job_id, shard_id, status, ts FROM exec_logs WHERE job_id = ? AND shard_id = ? ORDER BY id", (job_id, shard_id)).fetchall()
        return [dict(r) for r in rows]
