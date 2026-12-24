"""HITL suspend/resume 409 concurrency, Redis job lock, force rerun, recovery & auto_hitl=false."""
from __future__ import annotations

import asyncio
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.agents.catalog import ROLE_CATALOG
from app.core.config import get_settings
from app.db.crud import create_job
from app.db.models import Job, TaskNodeRow
from app.db.node_repo import upsert_node_state
from app.db.session import create_engine, create_redis_client, create_session_factory
from app.events.bus import EventBus
from app.hitl.service import finalize_suspend, resume_node, suspend_node
from app.main import create_app
from app.scheduler.recovery import rebuild_runtime_from_mysql
from app.scheduler.slot_lock import SlotManager
from app.schemas.api import ResumeRequest
from app.schemas.dag import NodeStatus, TaskNode


@pytest.mark.asyncio
async def test_resume_double_click_and_concurrent_409_and_job_lock(monkeypatch):
    app = create_app()
    async with app.router.lifespan_context(app):
        # Prevent engine loop from executing node after resume so we isolate CAS semantics
        monkeypatch.setattr(app.state.engine, "wake_up", lambda task_id: None)
        sf = app.state.session_factory
        redis = app.state.redis
        bus = EventBus(redis)
        task_id = f"job_cas_{uuid.uuid4().hex[:8]}"

        async with sf() as db:
            await create_job(db, job_id=task_id, requirement="CAS test", config_snapshot={"auto_hitl": True})
            n_b = TaskNode(node_id="B", title="B", goal_description="old goal", depends_on=["A"])
            n_a = TaskNode(node_id="A", title="A", goal_description="root A", status=NodeStatus.SUCCESS)
            n_d = TaskNode(node_id="D", title="D", goal_description="downstream D", depends_on=["B"])
            await upsert_node_state(db, task_id, n_a, output_json={"summary": "done A"}, commit=False)
            await upsert_node_state(db, task_id, n_b, commit=False)
            await upsert_node_state(db, task_id, n_d, commit=False)
            await db.commit()

        # Suspend B -> D must become blocked_by_hitl=True
        susp = await suspend_node(
            task_id=task_id, node_id="B", reason="连续 pytest 未通过",
            session_factory=sf, redis=redis, event_bus=bus, trigger="manual",
        )
        assert susp["status"] == "WAITING_HUMAN"
        assert susp["snapshot"]["affected_downstream"] == ["D"]
        assert await redis.exists(f"hitl:snapshot:{task_id}:B") == 1

        async with sf() as db:
            row_d = (await db.execute(select(TaskNodeRow).where(TaskNodeRow.job_id == task_id, TaskNodeRow.node_id == "D"))).scalar_one()
            assert row_d.definition_json["blocked_by_hitl"] is True

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1) Concurrent double-click resume: exactly one 200, one 409
            r1, r2 = await asyncio.gather(
                client.post(f"/api/tasks/{task_id}/resume", json={"node_id": "B", "goal_description": "new goal", "manual_agent_id": "CoderAgent-2"}),
                client.post(f"/api/tasks/{task_id}/resume", json={"node_id": "B", "goal_description": "other goal"}),
            )
            assert sorted([r1.status_code, r2.status_code]) == [200, 409]
            assert (r1 if r1.status_code == 409 else r2).json()["detail"]

            # 2) Sequential third click still 409
            r3 = await client.post(f"/api/tasks/{task_id}/resume", json={"node_id": "B"})
            assert r3.status_code == 409

            # 3) Redis lock held -> immediate 409
            await finalize_suspend(task_id=task_id, node_id="B", reason="re-suspend", session_factory=sf, redis=redis, event_bus=bus)
            await redis.set(f"lock:job:{task_id}", "other_holder", ex=30)
            r4 = await client.post(f"/api/tasks/{task_id}/resume", json={"node_id": "B"})
            assert r4.status_code == 409
            assert "恢复操作" in r4.json()["detail"]
            await redis.delete(f"lock:job:{task_id}")


@pytest.mark.asyncio
async def test_force_rerun_downstream_and_cache_context_version():
    settings = get_settings()
    engine = create_engine(settings.database_url)
    sf = create_session_factory(engine)
    redis = create_redis_client(settings.redis_url)
    bus = EventBus(redis)
    task_id = f"job_fr_{uuid.uuid4().hex[:8]}"

    try:
        async with sf() as db:
            await create_job(db, job_id=task_id, requirement="force rerun test")
            a = TaskNode(node_id="A", title="A", goal_description="a", status=NodeStatus.SUCCESS, context_version=1)
            b = TaskNode(node_id="B", title="B", goal_description="b", depends_on=["A"], status=NodeStatus.SUCCESS)
            c = TaskNode(node_id="C", title="C", goal_description="c", depends_on=["B"], status=NodeStatus.SUCCESS)
            for n in (a, b, c):
                await upsert_node_state(db, task_id, n, output_json={"summary": n.node_id}, commit=False)
            await db.commit()

        # Suspend an already-SUCCESS upstream node B manually
        await suspend_node(task_id=task_id, node_id="B", reason="人工修改 B 产物", session_factory=sf, redis=redis, event_bus=bus)

        # Default resume (force_rerun_downstream=False): SUCCESS downstream C is NOT forced to rerun
        r_def = await resume_node(task_id=task_id, req=ResumeRequest(node_id="B"), session_factory=sf, redis=redis, event_bus=bus)
        assert r_def["ok"] is True
        assert "C" not in r_def["rerun_nodes"]
        async with sf() as db:
            row_c = (await db.execute(select(TaskNodeRow).where(TaskNodeRow.job_id == task_id, TaskNodeRow.node_id == "C"))).scalar_one()
            assert row_c.status == NodeStatus.SUCCESS.value

        # Re-suspend B, then resume with force_rerun_downstream=True -> C reset to PENDING and context_version+1
        await finalize_suspend(task_id=task_id, node_id="B", reason="force test", session_factory=sf, redis=redis, event_bus=bus)
        old_c_ver = c.context_version
        r_force = await resume_node(
            task_id=task_id,
            req=ResumeRequest(node_id="B", force_rerun_downstream=True),
            session_factory=sf, redis=redis, event_bus=bus,
        )
        assert "C" in r_force["rerun_nodes"]
        async with sf() as db:
            row_c2 = (await db.execute(select(TaskNodeRow).where(TaskNodeRow.job_id == task_id, TaskNodeRow.node_id == "C"))).scalar_one()
            assert row_c2.status == NodeStatus.PENDING.value
            assert row_c2.context_version > old_c_ver
    finally:
        await redis.aclose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_sse_stream_last_event_id_replay():
    settings = get_settings()
    redis = create_redis_client(settings.redis_url)
    bus = EventBus(redis)
    task_id = f"job_sse_{uuid.uuid4().hex[:8]}"
    try:
        id1 = await bus.publish(task_id, "node_status_changed", {"node_id": "A", "to_status": "RUNNING"})
        id2 = await bus.publish(task_id, "hitl_required", {"node_id": "A", "reason": "test"})
        id3 = await bus.publish(task_id, "hitl_resolved", {"node_id": "A"})

        # Replay from id2 should only get id3
        backlog = await bus.replay_backlog(task_id, id2)
        assert len(backlog) == 1
        assert backlog[0][0] == id3 and backlog[0][1] == "hitl_resolved"

        # Live subscribe from id1 should yield id2, id3 and then keepalive pings
        got = []
        gen = bus.subscribe(task_id, last_event_id=id1, ping_interval_sec=0.2)
        async for eid, etype, text in gen:
            got.append((eid, etype, text))
            if etype == "ping":
                break
        assert got[0][0] == id2 and got[0][1] == "hitl_required"
        assert "event: hitl_required" in got[0][2] and f"id: {id2}" in got[0][2]
        assert got[-1][2] == ": ping\n\n"
        await gen.aclose()
    finally:
        await redis.aclose()


@pytest.mark.asyncio
async def test_redis_restart_recovery_from_mysql():
    settings = get_settings()
    engine = create_engine(settings.database_url)
    sf = create_session_factory(engine)
    redis = create_redis_client(settings.redis_url)
    sm = SlotManager(redis)
    task_id = f"job_rec_{uuid.uuid4().hex[:8]}"

    try:
        async with sf() as db:
            await create_job(db, job_id=task_id, requirement="recovery test")
            r1 = TaskNode(node_id="R1", title="running 1", goal_description="g", status=NodeStatus.RUNNING, assigned_agent_id="CoderAgent-1")
            r2 = TaskNode(node_id="R2", title="running 2", goal_description="g", status=NodeStatus.RUNNING, assigned_agent_id="CoderAgent-1")
            w1 = TaskNode(node_id="W1", title="wait human", goal_description="g", status=NodeStatus.WAITING_HUMAN)
            for n in (r1, r2, w1):
                await upsert_node_state(db, task_id, n, commit=False)
            await db.commit()

        # Simulate Redis restart losing slot ZSETs and heartbeats
        async for key in redis.scan_iter(match="agent:slots:*", count=100):
            await redis.delete(key)
        async for key in redis.scan_iter(match="agent:hb:*", count=100):
            await redis.delete(key)
        assert await sm.used_slots("CoderAgent-1") == 0

        summary = await rebuild_runtime_from_mysql(sf, redis, slot_manager=sm)
        assert summary["nodes_status"][task_id]["R1"] == "RUNNING"
        assert summary["nodes_status"][task_id]["W1"] == "WAITING_HUMAN"
        assert await sm.used_slots("CoderAgent-1") == 2  # rebuilt occupied slots from MySQL RUNNING rows
        free = await sm.free_slots("CoderAgent-1", max_slots=ROLE_CATALOG["CoderAgent"].max_slots)
        assert free == ROLE_CATALOG["CoderAgent"].max_slots - 2
        assert await sm.is_online("CoderAgent-1") is True
    finally:
        for aid in ("CoderAgent-1", "CoderAgent-2"):
            await sm.clear(aid)
        await redis.aclose()
        await engine.dispose()
