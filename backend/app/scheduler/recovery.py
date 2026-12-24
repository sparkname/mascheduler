"""Redis restart recovery from MySQL single source of truth (§3.4).

When Redis restarts (or flushes its keys), node states remain persisted in MySQL.
This routine:
1. Rebuilds `agent:slots:{agent_id}` ZSETs from RUNNING rows in MySQL so occupied slots
   are restored and free slots can never be over-issued to already-running tasks.
2. Refreshes instance heartbeat keys `agent:hb:{agent_id}` (TTL 15s).
3. Returns a summary mapping of restored jobs/nodes/slots (also clears stale job locks).
"""
from __future__ import annotations

import logging
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.catalog import ROLE_CATALOG, default_agent_specs
from app.db.models import Job, TaskNodeRow
from app.scheduler.slot_lock import SlotManager

logger = logging.getLogger(__name__)


async def rebuild_runtime_from_mysql(
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    *,
    slot_manager: SlotManager | None = None,
) -> dict[str, Any]:
    sm = slot_manager or SlotManager(redis_client)
    specs = {aid: spec for aid, spec in default_agent_specs()}

    async with session_factory() as db:
        jobs = (await db.execute(select(Job))).scalars().all()
        rows = (await db.execute(select(TaskNodeRow))).scalars().all()

    running_by_agent: dict[str, int] = {}
    nodes_status: dict[str, dict[str, str]] = {}
    for r in rows:
        nodes_status.setdefault(r.job_id, {})[r.node_id] = r.status
        if r.status == "RUNNING" and r.assigned_agent_id:
            running_by_agent[r.assigned_agent_id] = running_by_agent.get(r.assigned_agent_id, 0) + 1

    rebuilt_slots: dict[str, int] = {}
    for agent_id, spec in specs.items():
        await sm.clear(agent_id)
        want = min(running_by_agent.get(agent_id, 0), spec.max_slots)
        got = 0
        for i in range(want):
            tok = await sm.acquire(
                agent_id,
                token=f"recovered_{agent_id}_{i}",
                max_slots=spec.max_slots,
            )
            if tok:
                got += 1
        rebuilt_slots[agent_id] = got
        await sm.heartbeat(agent_id, ttl_sec=15)

    # Clear stale resume locks left from crashed process (short TTL on new ones anyway)
    async for key in redis_client.scan_iter(match="lock:job:*", count=100):
        await redis_client.delete(key)

    logger.info(
        "Redis runtime rebuilt from MySQL: %d jobs, %d node rows, running_by_agent=%s",
        len(jobs),
        len(rows),
        running_by_agent,
    )
    return {
        "job_count": len(jobs),
        "node_count": len(rows),
        "job_statuses": {j.id: j.status for j in jobs},
        "nodes_status": nodes_status,
        "running_by_agent": running_by_agent,
        "rebuilt_used_slots": rebuilt_slots,
    }
