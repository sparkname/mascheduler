"""HITL suspend / resume service (§5.1, §5.2, §5.3).

Suspend:
1. status -> WAITING_HUMAN + hitl_reason (RUNNING uses cooperative cancellation flag)
2. snapshot (definition_json, upstream output refs, last 3 retry error briefs, transitive
   downstream IDs) persisted to task_nodes.snapshot_json AND Redis hot key (TTL 24h)
3. all transitive downstream nodes set blocked_by_hitl=True; non-downstream branches untouched
4. publish SSE hitl_required to Redis Stream sse:stream:{task_id}

Resume:
- Redis lock `lock:job:{task_id}` (SET NX EX 30) -> 409 on concurrent lock contention
- DB CAS `WHERE status='WAITING_HUMAN'` -> 409 on double-click / concurrent browser resume
- update goal_description / extra_constraints / manual_agent_id / model_tier / timeout, reset
  retry_count, bump context_version, clear fault injection, log before/after to execution_logs
- publish SSE hitl_resolved + wake engine to rerun only the resumed node & non-success descendants
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.fault import clear_fault, get_fault
from app.db.crud import save_execution_log
from app.db.models import ExecutionLog, Job, TaskNodeRow
from app.db.node_repo import cas_update_node_status, row_to_node, upsert_node_state
from app.events.bus import EventBus
from app.schemas.api import ResumeRequest
from app.schemas.dag import NodeStatus, TaskNode
from app.schemas.envelope import MessageEnvelope, TokenUsage
from app.scheduler.topology import downstream_closure

logger = logging.getLogger(__name__)

RELEASE_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

from datetime import timedelta

BEIJING_TZ = timezone(timedelta(hours=8))


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone(BEIJING_TZ).isoformat()


def hitl_snapshot_key(task_id: str, node_id: str) -> str:
    return f"hitl:snapshot:{task_id}:{node_id}"


async def _get_row(db: AsyncSession, task_id: str, node_id: str) -> TaskNodeRow:
    res = await db.execute(
        select(TaskNodeRow).where(
            TaskNodeRow.job_id == task_id, TaskNodeRow.node_id == node_id
        )
    )
    row = res.scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail=f"节点不存在: {node_id}")
    return row


async def finalize_suspend(
    *,
    task_id: str,
    node_id: str,
    reason: str,
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    event_bus: EventBus,
    engine: Any | None = None,
    trigger: str = "manual",
) -> dict[str, Any]:
    """Atomically mark node WAITING_HUMAN, persist snapshot and block downstream."""
    updated_nodes: dict[str, TaskNode] = {}
    async with session_factory() as db:
        row = await _get_row(db, task_id, node_id)
        all_rows_res = await db.execute(
            select(TaskNodeRow).where(TaskNodeRow.job_id == task_id)
        )
        all_rows = {r.node_id: r for r in all_rows_res.scalars().all()}

        if row.status == NodeStatus.WAITING_HUMAN.value:
            snap = (row.snapshot_json or {}) if isinstance(row.snapshot_json, dict) else {}
            return {"node_id": node_id, "status": "WAITING_HUMAN", "snapshot": snap, "already_suspended": True}

        prev_status = row.status
        node = row_to_node(row)
        node.status = NodeStatus.WAITING_HUMAN
        node.hitl_reason = reason
        node.blocked_by_hitl = False

        # Last 3 retry error briefs from recent execution_logs / snapshot history
        logs = (
            (
                await db.execute(
                    select(ExecutionLog)
                    .where(
                        ExecutionLog.job_id == task_id,
                        ExecutionLog.node_id == node_id,
                        ExecutionLog.action == "AGENT_RUN",
                    )
                    .order_by(ExecutionLog.id.desc())
                    .limit(6)
                )
            )
            .scalars()
            .all()
        )
        recent_errors: list[str] = []
        for lg in logs:
            vj = lg.verdict_json or {}
            brief = vj.get("error_brief") or vj.get("summary") or ""
            if not vj.get("passed", True) and brief:
                recent_errors.append(str(brief)[:220])
            if len(recent_errors) >= 3:
                break
        prev_snap = row.snapshot_json if isinstance(row.snapshot_json, dict) else {}
        hist = list(prev_snap.get("retry_history") or [])
        combined_hist = (hist + list(reversed(recent_errors)))[-3:]
        if not combined_hist:
            combined_hist = [reason]

        nodes_map = {nid: row_to_node(r) for nid, r in all_rows.items()}
        desc_ids = sorted(downstream_closure(list(nodes_map.values()), node_id))

        upstream_refs: dict[str, Any] = {}
        for dep in node.depends_on:
            r = all_rows.get(dep)
            if r is not None:
                upstream_refs[dep] = {
                    "status": r.status,
                    "output_ref": r.definition_json.get("output_ref"),
                    "summary": (r.output_json or {}).get("summary", "")[:500],
                }

        snapshot = {
            "task_id": task_id,
            "node_id": node_id,
            "reason": reason,
            "trigger": trigger,
            "current_prompt": node.goal_description,
            "extra_constraints": node.extra_constraints,
            "current_agent_id": node.assigned_agent_id,
            "retry_history": combined_hist[-3:],
            "affected_downstream": desc_ids,
            "snapshot_time": now_iso(),
            "definition_json": node.model_dump(mode="json"),
            "upstream_refs": upstream_refs,
        }

        # Mark transitive downstream blocked_by_hitl=True without touching non-downstream nodes
        status_by_id = {nid: n.status for nid, n in nodes_map.items()}
        status_by_id[node_id] = NodeStatus.WAITING_HUMAN
        for did in desc_ids:
            dn = nodes_map[did]
            if dn.status not in (NodeStatus.SUCCESS, NodeStatus.FAILED, NodeStatus.SKIPPED, NodeStatus.WAITING_HUMAN):
                dn.blocked_by_hitl = True
                updated_nodes[did] = dn
                await upsert_node_state(db, task_id, dn, commit=False)

        updated_nodes[node_id] = node
        await upsert_node_state(db, task_id, node, snapshot_json=snapshot, commit=False)
        # Log human/auto takeover into execution_logs (zero extra token usage)
        await save_execution_log(
            db,
            job_id=task_id,
            node_id=node_id,
            attempt_no=node.retry_count,
            agent_id=node.assigned_agent_id,
            action="HITL_SUSPEND",
            response_text=reason,
            verdict_json={"reason": reason, "trigger": trigger, "prev_status": prev_status, "snapshot": snapshot},
            usage=TokenUsage(),
            cost_yuan=0.0,
            envelope=MessageEnvelope(
                trace_id=f"trace_{task_id}",
                task_id=task_id,
                node_id=node_id,
                from_agent="HumanUser" if trigger.startswith("manual") else "SchedulerEngine",
                to_agent="SchedulerEngine",
                msg_type="CONTROL",
                payload={"command": "SUSPEND", "reason": reason, "trigger": trigger},
            ).model_dump(),
            commit=False,
        )
        await db.commit()

    from app.scheduler.topology import aggregate_job_status
    # Aggregate job status from updated node states
    status_by_id[node_id] = NodeStatus.WAITING_HUMAN
    agg_status = aggregate_job_status(status_by_id.values())
    async with session_factory() as db2:
        job2 = await db2.get(Job, task_id)
        if job2 is not None:
            job2.status = agg_status.value
            await db2.commit()

    # Redis hot snapshot for millisecond modal reads
    try:
        await redis.setex(
            hitl_snapshot_key(task_id, node_id),
            24 * 3600,
            json.dumps(snapshot, ensure_ascii=False),
        )
    except Exception as exc:
        logger.warning("Failed to write Redis hot HITL snapshot: %s", exc)

    # Keep engine's in-memory runtime consistent synchronously
    if engine is not None and hasattr(engine, "apply_external_node_updates"):
        engine.apply_external_node_updates(task_id, updated_nodes)

    # SSE push: node_status_changed + hitl_required (§5.1 payload)
    await event_bus.publish(
        task_id,
        "node_status_changed",
        {
            "node_id": node_id,
            "from_status": prev_status,
            "to_status": NodeStatus.WAITING_HUMAN.value,
            "agent_id": node.assigned_agent_id,
            "retry_count": node.retry_count,
        },
    )
    sse_payload = {
        "event": "hitl_required",
        "task_id": task_id,
        "node_id": node_id,
        "reason": reason,
        "current_prompt": node.goal_description,
        "extra_constraints": node.extra_constraints,
        "current_agent_id": node.assigned_agent_id,
        "retry_history": snapshot["retry_history"],
        "affected_downstream": desc_ids,
        "snapshot_time": snapshot["snapshot_time"],
    }
    await event_bus.publish(task_id, "hitl_required", sse_payload)

    return {"node_id": node_id, "status": "WAITING_HUMAN", "snapshot": snapshot}


async def suspend_node(
    *,
    task_id: str,
    node_id: str,
    reason: str,
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    event_bus: EventBus,
    engine: Any | None = None,
    trigger: str = "manual",
) -> dict[str, Any]:
    """Public suspend entry; RUNNING nodes use cooperative cancellation (§5.1 第1步)."""
    async with session_factory() as db:
        row = await _get_row(db, task_id, node_id)
        cur_status = row.status

    if cur_status == NodeStatus.WAITING_HUMAN.value:
        async with session_factory() as db:
            row = await _get_row(db, task_id, node_id)
            snap = row.snapshot_json or {}
        return {"node_id": node_id, "status": "WAITING_HUMAN", "snapshot": snap, "already_suspended": True}

    # SUCCESS 允许人工重新挂起以便改 prompt / force_rerun_downstream（既有 HITL 闭环）。
    # FAILED / SKIPPED 没有可恢复的成功产物，拒绝以免破坏批测终态。
    if cur_status in (NodeStatus.FAILED.value, NodeStatus.SKIPPED.value):
        raise HTTPException(status_code=409, detail=f"终态节点不能挂起: {cur_status}")

    if cur_status == NodeStatus.RUNNING.value and trigger == "manual" and engine is not None:
        live = False
        if hasattr(engine, "has_live_node_task"):
            live = bool(engine.has_live_node_task(task_id, node_id))
        if live:
            engine.request_cooperative_cancel(task_id, node_id, reason)
            return {
                "node_id": node_id,
                "status": "CANCELLING",
                "message": "已设置协作式取消标记，当前 LLM/沙箱调用返回后进入 WAITING_HUMAN",
            }
        # Process restart or dead coroutine: land suspend immediately.

    return await finalize_suspend(
        task_id=task_id,
        node_id=node_id,
        reason=reason,
        session_factory=session_factory,
        redis=redis,
        event_bus=event_bus,
        engine=engine,
        trigger=trigger,
    )


async def resume_node(
    *,
    task_id: str,
    req: ResumeRequest,
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    event_bus: EventBus,
    engine: Any | None = None,
) -> dict[str, Any]:
    lock_key = f"lock:job:{task_id}"
    lock_token = f"resume_{uuid.uuid4().hex[:12]}"
    acquired = await redis.set(lock_key, lock_token, nx=True, ex=30)
    if not acquired:
        raise HTTPException(status_code=409, detail="该任务正在执行恢复操作，请稍候")

    try:
        updated_map: dict[str, TaskNode] = {}
        async with session_factory() as db:
            row = await _get_row(db, task_id, req.node_id)
            if row.status != NodeStatus.WAITING_HUMAN.value:
                raise HTTPException(status_code=409, detail="节点已被恢复或不在挂起状态，无法恢复")

            rows_res = await db.execute(
                select(TaskNodeRow).where(TaskNodeRow.job_id == task_id)
            )
            all_rows = {r.node_id: r for r in rows_res.scalars().all()}
            nodes_map = {nid: row_to_node(r) for nid, r in all_rows.items()}

            desc_ids = sorted(downstream_closure(list(nodes_map.values()), req.node_id))
            for did in desc_ids:
                dn = nodes_map[did]
                if dn.status in (NodeStatus.RUNNING, NodeStatus.WAITING_HUMAN):
                    raise HTTPException(
                        status_code=409, detail=f"下游 {dn.node_id} 状态冲突"
                    )

            before = dict(row.definition_json or {})
            node = row_to_node(row)
            if req.goal_description:
                node.goal_description = req.goal_description
            if req.extra_constraints is not None:
                node.extra_constraints = req.extra_constraints
            node.manual_agent_id = req.manual_agent_id
            if req.model_tier:
                node.model_tier = req.model_tier
            if req.extra_timeout_sec:
                node.timeout_sec = req.extra_timeout_sec
            node.retry_count = 0
            node.context_version += 1
            node.row_version += 1
            node.blocked_by_hitl = False
            node.hitl_reason = None
            node.critic_score = None
            node.status = NodeStatus.READY

            # Step 2 of §5.3: downstream unblock + selective reset
            for did in desc_ids:
                dn = nodes_map[did]
                other_hitl = any(
                    d != req.node_id and nodes_map[d].status == NodeStatus.WAITING_HUMAN
                    for d in dn.depends_on
                )
                dn.blocked_by_hitl = other_hitl
                if dn.status in (NodeStatus.PENDING, NodeStatus.READY) or req.force_rerun_downstream:
                    dn.status = NodeStatus.PENDING
                    if req.force_rerun_downstream:
                        dn.context_version += 1
                updated_map[did] = dn

            node_row_version_target = node.row_version
            node.row_version = node_row_version_target
            ok_cas = await cas_update_node_status(
                db, task_id, req.node_id, NodeStatus.WAITING_HUMAN.value, node
            )
            if not ok_cas:
                await db.rollback()
                raise HTTPException(status_code=409, detail="节点已被恢复或不在挂起状态")

            updated_map[req.node_id] = node
            for did, dn in updated_map.items():
                if did != req.node_id:
                    await upsert_node_state(db, task_id, dn, commit=False)

            prev_snap = row.snapshot_json if isinstance(row.snapshot_json, dict) else {}
            snapshot_to_save = {
                **prev_snap,
                "last_resolved_at": now_iso(),
                "last_resume_request": req.model_dump(),
            }

            # Persist HITL_RESUME audit log with before/after snapshots
            rerun_non_success = [
                did for did in desc_ids if nodes_map[did].status != NodeStatus.SUCCESS
            ]
            await save_execution_log(
                db,
                job_id=task_id,
                node_id=req.node_id,
                attempt_no=0,
                agent_id=node.manual_agent_id or node.assigned_agent_id,
                action="HITL_RESUME",
                prompt_text=before.get("goal_description", ""),
                response_text=node.goal_description,
                verdict_json={
                    "before": before,
                    "after": node.model_dump(mode="json"),
                    "request": req.model_dump(),
                    "rerun_nodes": [req.node_id] + rerun_non_success,
                },
                usage=TokenUsage(),
                cost_yuan=0.0,
                envelope=MessageEnvelope(
                    trace_id=f"trace_{task_id}",
                    task_id=task_id,
                    node_id=req.node_id,
                    from_agent="HumanUser",
                    to_agent="SchedulerEngine",
                    msg_type="CONTROL",
                    payload={
                        "command": "RESUME",
                        "goal_description": node.goal_description,
                        "extra_constraints": node.extra_constraints,
                        "manual_agent_id": node.manual_agent_id,
                    },
                ).model_dump(),
                commit=False,
            )

            # Persist snapshot back onto row inside same transaction
            await db.flush()
            fresh_res = await db.execute(
                select(TaskNodeRow).where(
                    TaskNodeRow.job_id == task_id, TaskNodeRow.node_id == req.node_id
                )
            )
            fresh_row = fresh_res.scalar_one()
            fresh_row.snapshot_json = snapshot_to_save

            # Update Job status away from terminal/WAITING_HUMAN since work resumes
            job = await db.get(Job, task_id)
            if job is not None:
                job.status = "RUNNING"
            await db.commit()

        # Clear Redis hot snapshot + clear demo fault injection for human-intervened node
        fault_was_set = await get_fault(redis, task_id, req.node_id)
        await clear_fault(redis, task_id, req.node_id)
        try:
            await redis.delete(hitl_snapshot_key(task_id, req.node_id))
        except Exception:
            pass

        rerun_nodes = [req.node_id] + rerun_non_success
        reused_upstream = sorted(
            nid
            for nid, st in [
                (k, nodes_map[k].status) for k in nodes_map if k not in desc_ids and k != req.node_id
            ]
            if st == NodeStatus.SUCCESS
        )

        # Sync engine in-memory state synchronously then emit events & wake
        if engine is not None and hasattr(engine, "apply_external_node_updates"):
            engine.apply_external_node_updates(
                task_id, updated_map, reset_force_rerun=req.force_rerun_downstream, desc_ids=desc_ids
            )

        await event_bus.publish(
            task_id,
            "hitl_resolved",
            {
                "node_id": req.node_id,
                "by": "human",
                "rerun_scope": len(rerun_nodes),
                "rerun_nodes": rerun_nodes,
                "manual_agent_id": node.manual_agent_id,
                "fault_cleared": bool(fault_was_set),
            },
        )
        await event_bus.publish(
            task_id,
            "node_status_changed",
            {
                "node_id": req.node_id,
                "from_status": NodeStatus.WAITING_HUMAN.value,
                "to_status": NodeStatus.READY.value,
                "agent_id": node.manual_agent_id,
                "retry_count": 0,
            },
        )

        if engine is not None and hasattr(engine, "wake_up"):
            engine.wake_up(task_id)

        return {
            "ok": True,
            "node_id": req.node_id,
            "rerun_scope": len(rerun_nodes),
            "rerun_nodes": rerun_nodes,
            "reused_upstream": reused_upstream,
        }
    finally:
        try:
            await redis.eval(RELEASE_LOCK_LUA, 1, lock_key, lock_token)
        except Exception:
            pass
