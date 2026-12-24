from datetime import datetime, timezone
from solution import next_cron_time, SchedulerCore


def epoch(y, mo, d, h, mi, s=0):
    return datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc).timestamp()


def test_cron_step_and_daily():
    t = epoch(2026, 6, 1, 12, 0, 30)
    assert next_cron_time("*/15 * * * *", t) == epoch(2026, 6, 1, 12, 15, 0)
    t2 = epoch(2026, 6, 1, 9, 0, 0)
    assert next_cron_time("0 9 * * *", t2) == epoch(2026, 6, 2, 9, 0, 0)
    t3 = epoch(2026, 6, 1, 8, 59, 59)
    assert next_cron_time("0 9 * * *", t3) == epoch(2026, 6, 1, 9, 0, 0)


def test_lease_contention_and_failover_timeout():
    sc = SchedulerCore(":memory:")
    jid = sc.submit_job("report", "*/5 * * * *", shard_total=2)
    assert sc.acquire_lease(jid, 0, "worker-A", now=1000.0, lease_seconds=30.0) is True
    assert sc.acquire_lease(jid, 0, "worker-B", now=1001.0, lease_seconds=30.0) is False
    # 不同分片独立租约
    assert sc.acquire_lease(jid, 1, "worker-B", now=1001.0, lease_seconds=30.0) is True
    # 宕机超时后其他 worker 可接管
    assert sc.acquire_lease(jid, 0, "worker-B", now=1030.0, lease_seconds=30.0) is True
    assert sc.acquire_lease(jid, 0, "worker-A", now=1031.0, lease_seconds=30.0) is False


def test_failure_retry_and_logs():
    sc = SchedulerCore(":memory:")
    jid = sc.submit_job("clean", "0 * * * *")
    r1 = sc.record_execution(jid, 0, "failed", ts=10.0, max_retries=2, backoff_seconds=5.0)
    r2 = sc.record_execution(jid, 0, "failed", ts=20.0, max_retries=2, backoff_seconds=5.0)
    r3 = sc.record_execution(jid, 0, "failed", ts=30.0, max_retries=2, backoff_seconds=5.0)
    assert r1["retry_scheduled"] is True and r1["next_retry_ts"] == 15.0
    assert r2["retry_scheduled"] is True and r2["next_retry_ts"] == 25.0
    assert r3["retry_scheduled"] is False and r3["next_retry_ts"] is None
    sc.record_execution(jid, 0, "success", ts=40.0)
    logs = sc.query_logs(jid, 0)
    assert len(logs) == 4 and logs[0]["status"] == "failed" and logs[-1]["status"] == "success"
    assert sc.query_logs(jid, 1) == []
