"""Redis Lua slot lock stress & watchdog tests against real Redis container (DB 15)."""
from __future__ import annotations

import asyncio

import pytest
import redis.asyncio as aioredis

from app.core.config import get_settings
from app.scheduler.allocator import AgentInfo, Allocator
from app.scheduler.slot_lock import SlotManager, SlotWatchdog, slot_key
from app.schemas.dag import TaskNode

def _redis_db15_url() -> str:
    base = get_settings().redis_url
    if base.rstrip("/").endswith("/0"):
        return base.rsplit("/", 1)[0] + "/15"
    return base.rstrip("/") + "/15"


REDIS_DB15_URL = _redis_db15_url()


@pytest.fixture
async def redis_client():
    client = aioredis.from_url(REDIS_DB15_URL, decode_responses=True)
    try:
        await client.ping()
    except Exception as exc:
        await client.aclose()
        pytest.skip(f"Redis 容器未连接: {exc}")
    await client.flushdb()
    yield client
    await client.flushdb()
    await client.aclose()


@pytest.mark.asyncio
async def test_20_coroutines_acquire_4_slots_no_overissue_and_no_leak(redis_client):
    """DoD: 20 coroutines compete for 4 slots; in-flight holders <= 4 always; zero residual."""
    sm = SlotManager(redis_client, default_max_slots=4, default_lease_sec=10)
    agent_id = "StressAgent-1"

    # Part A: single atomic burst — exactly 4 win, 16 fail
    tokens = await asyncio.gather(
        *(sm.acquire(agent_id, token=f"burst_{i}", max_slots=4) for i in range(20))
    )
    won = [t for t in tokens if t is not None]
    assert len(won) == 4
    assert await sm.used_slots(agent_id) == 4
    for t in won:
        assert await sm.release(agent_id, t) is True
    assert await sm.used_slots(agent_id) == 0

    # Part B: 20 concurrent worker coroutines looping until they get a slot, holding it briefly
    in_flight = 0
    max_in_flight = 0
    completed = 0
    lock = asyncio.Lock()

    async def worker(wid: int):
        nonlocal in_flight, max_in_flight, completed
        my_token = f"worker_{wid}"
        while True:
            tok = await sm.acquire(agent_id, token=my_token, max_slots=4)
            if tok is not None:
                break
            await asyncio.sleep(0.005)
        async with lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        # Simulate real work duration; during this window check live ZCARD never > 4
        used_now = await sm.used_slots(agent_id)
        assert used_now <= 4, f"超发！当前占用 {used_now} > 4"
        await asyncio.sleep(0.02)
        async with lock:
            in_flight -= 1
        released = await sm.release(agent_id, my_token)
        assert released is True
        async with lock:
            completed += 1

    await asyncio.gather(*(worker(i) for i in range(20)))
    assert completed == 20
    assert 4 <= max_in_flight <= 4, f"最大在途数应为 4，实际 {max_in_flight}"
    assert await sm.used_slots(agent_id) == 0  # 无残留泄漏


@pytest.mark.asyncio
async def test_expired_lease_auto_cleaned_and_loadfree_reads_live_redis(redis_client):
    sm = SlotManager(redis_client, default_max_slots=2, default_lease_sec=180)
    agent_id = "CoderAgent-1"

    # Short lease 0.2s, simulate worker crash (never release)
    tok = await sm.acquire(agent_id, lease_sec=0.2)
    assert tok is not None
    assert await sm.used_slots(agent_id) == 1

    # Allocate long-running remaining slot -> LoadFree reflects 1/2 occupied via Redis
    allocator = Allocator(slot_manager=sm, settings=get_settings())
    c = AgentInfo(agent_id=agent_id, role="CoderAgent", tags=["python"], max_slots=2)
    node = TaskNode(node_id="n", title="t", goal_description="g", required_tags=["python"])
    await allocator.refresh_live_state([c])
    assert c.used_slots == 1 and c.load_free == 0.5

    # Wait past lease expiry -> expired token reclaimed automatically by Lua
    await asyncio.sleep(0.25)
    assert await sm.used_slots(agent_id) == 0
    await allocator.refresh_live_state([c])
    assert c.used_slots == 0 and c.load_free == 1.0


@pytest.mark.asyncio
async def test_watchdog_renews_running_slot_and_stops_cleanly(redis_client):
    sm = SlotManager(redis_client, default_max_slots=1, default_lease_sec=1)
    agent_id = "LongJobAgent-1"
    lease_sec = 0.4

    tok = await sm.acquire(agent_id, lease_sec=lease_sec)
    assert tok is not None

    wd = SlotWatchdog(sm, interval_sec=0.1, lease_sec=lease_sec)
    wd.track(agent_id, tok, lease_sec=lease_sec)
    wd.start()
    try:
        # Hold for 2x the original lease duration; without watchdog it would have expired
        await asyncio.sleep(0.85)
        assert await sm.used_slots(agent_id) == 1, "看门狗续期失败，槽位被错误回收"
        assert wd.renew_count >= 3
    finally:
        await wd.stop()

    # Stop watchdog and release -> slot immediately freed, renew on released token returns False
    assert await wd.release_and_untrack(agent_id, tok) is True
    assert await sm.renew(agent_id, tok, lease_sec=lease_sec) is False  # 不复活已释放令牌
    assert await sm.used_slots(agent_id) == 0
    assert wd.tracked_count == 0

    # Another acquired token WITHOUT watchdog expires on schedule (crash safety)
    tok2 = await sm.acquire(agent_id, lease_sec=0.2)
    assert tok2 is not None
    await asyncio.sleep(0.25)
    assert await sm.used_slots(agent_id) == 0


@pytest.mark.asyncio
async def test_heartbeat_keys(redis_client):
    sm = SlotManager(redis_client)
    aid = "CoderAgent-1"
    assert await sm.is_online(aid) is False
    await sm.heartbeat(aid, ttl_sec=15)
    assert await sm.is_online(aid) is True
    ttl = await redis_client.ttl(f"agent:hb:{aid}")
    assert 10 <= ttl <= 15
