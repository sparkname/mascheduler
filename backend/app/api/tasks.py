"""Task lifecycle, HITL, fault-injection and snapshot REST APIs (§7)."""
from __future__ import annotations

import json
import logging
from collections import Counter
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.fault import set_fault
from app.db.crud import create_job
from app.db.models import ExecutionLog, Job, TaskNodeRow
from app.db.node_repo import row_to_node
from app.hitl.service import hitl_snapshot_key, resume_node, suspend_node
from app.schemas.api import (
    CreateTaskRequest,
    CreateTaskResponse,
    InjectFaultRequest,
    ResumeRequest,
    SuspendRequest,
)
from app.schemas.dag import DagSpec, NodeStatus
from app.scheduler.topology import analyze_dag

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("", response_model=CreateTaskResponse)
async def create_task(body: CreateTaskRequest, request: Request) -> CreateTaskResponse:
    import uuid

    settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    task_id = f"job_{uuid.uuid4().hex[:10]}"
    cfg_snapshot = {
        "auto_hitl": settings.auto_hitl if body.auto_hitl is None else body.auto_hitl,
        "cache_enabled": settings.cache_enabled if body.cache_enabled is None else body.cache_enabled,
        "weights_override": body.weights_override,
        "preset_dag_id": body.preset_dag_id,
        "preset_dag": body.preset_dag,
        "max_concurrency": body.max_concurrency or 8,
        "l2_enabled": True,
    }
    if body.preset_dag is not None:
        try:
            dag = DagSpec.model_validate(body.preset_dag)
            if not (1 <= len(dag.nodes) <= 20):
                raise HTTPException(status_code=400, detail="preset_dag 节点数必须在 1~20")
            analyze_dag(dag)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"preset_dag 非法: {exc}") from exc

    async with session_factory() as db:
        await create_job(
            db,
            job_id=task_id,
            requirement=body.requirement,
            policy=body.policy,
            status="PENDING",
            config_snapshot=cfg_snapshot,
        )

    if body.auto_start:
        request.app.state.engine.wake_up(task_id)
        return CreateTaskResponse(task_id=task_id, status="RUNNING")
    return CreateTaskResponse(task_id=task_id, status="PENDING")


@router.get("")
async def list_tasks(
    request: Request, include_benchmark: bool = False
) -> list[dict[str, Any]]:
    session_factory = request.app.state.session_factory
    async with session_factory() as db:
        rows = (
            (
                await db.execute(
                    select(Job).order_by(Job.created_at.desc(), Job.id.desc()).limit(200)
                )
            )
            .scalars()
            .all()
        )
    if not include_benchmark:
        rows = [
            j for j in rows if not (j.config_snapshot or {}).get("benchmark_batch_id")
        ]
    rows = rows[:50]
    return [
        {
            "task_id": j.id,
            "requirement": j.requirement[:200],
            "status": j.status,
            "policy": j.policy,
            "total_tokens": j.total_tokens,
            "cost_yuan": j.cost_yuan,
            "created_at": j.created_at.isoformat() if j.created_at else None,
        }
        for j in rows
    ]


@router.get("/{task_id}")
async def get_task_snapshot(task_id: str, request: Request) -> dict[str, Any]:
    session_factory = request.app.state.session_factory
    redis = request.app.state.redis
    async with session_factory() as db:
        job = await db.get(Job, task_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"任务不存在: {task_id}")
        rows = (
            (await db.execute(select(TaskNodeRow).where(TaskNodeRow.job_id == task_id)))
            .scalars()
            .all()
        )
        log_rows = (
            (
                await db.execute(
                    select(ExecutionLog.node_id, ExecutionLog.action).where(
                        ExecutionLog.job_id == task_id,
                        ExecutionLog.action.in_(["AGENT_RUN", "DISPATCH_REQ"]),
                    )
                )
            )
            .all()
        )

    agent_run_counts = Counter(nid for nid, act in log_rows if act == "AGENT_RUN" and nid)
    req_counts = Counter(nid for nid, act in log_rows if act == "DISPATCH_REQ" and nid)

    nodes = [row_to_node(r) for r in rows]
    depths: dict[str, int] = {}
    edges: list[dict[str, str]] = []
    if nodes:
        try:
            topo = analyze_dag(DagSpec(root_goal=job.requirement, nodes=nodes))
            depths = topo.depth
            edges = [{"source": s, "target": t} for s, t in topo.edges]
        except Exception:
            for n in nodes:
                depths[n.node_id] = 0
            edges = [
                {"source": d, "target": n.node_id} for n in nodes for d in n.depends_on
            ]

    hitl_snapshots: dict[str, Any] = {}
    for r in rows:
        if r.status == NodeStatus.WAITING_HUMAN.value:
            hot = None
            try:
                raw = await redis.get(hitl_snapshot_key(task_id, r.node_id))
                if raw:
                    hot = json.loads(raw)
            except Exception:
                hot = None
            hitl_snapshots[r.node_id] = hot or r.snapshot_json or {}

    output_summaries = {
        r.node_id: ((r.output_json or {}).get("summary", "")[:300] if r.output_json else None)
        for r in rows
    }

    makespan = 0.0
    now_naive = __import__("datetime").datetime.now()
    if job.started_at:
        end = job.finished_at or now_naive
        makespan = max(0.0, (end - job.started_at).total_seconds())

    # High-water mark of Redis Stream so a refreshed page can subscribe ONLY to post-snapshot deltas
    last_event_id: str | None = None
    try:
        tail = await redis.xrevrange(f"sse:stream:{task_id}", count=1)
        if tail:
            last_event_id = tail[0][0] if isinstance(tail[0][0], str) else tail[0][0].decode()
    except Exception:
        last_event_id = None

    row_times = {r.node_id: (r.started_at, r.finished_at) for r in rows}

    node_items = []
    for n in nodes:
        st, fin = row_times.get(n.node_id, (None, None))
        dur = None
        if st is not None:
            dur = max(0.0, ((fin or now_naive) - st).total_seconds())
        node_items.append(
            {
                **n.model_dump(mode="json"),
                "depth": depths.get(n.node_id, 0),
                "run_count": agent_run_counts.get(n.node_id, 0),
                "dispatch_count": req_counts.get(n.node_id, 0),
                "output_summary": output_summaries.get(n.node_id),
                "started_at": st.isoformat() if st else None,
                "finished_at": fin.isoformat() if fin else None,
                "duration_sec": round(dur, 2) if dur is not None else None,
            }
        )

    return {
        "task_id": job.id,
        "requirement": job.requirement,
        "status": job.status,
        "policy": job.policy,
        "total_tokens": job.total_tokens,
        "cost_yuan": job.cost_yuan,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "makespan_sec": round(makespan, 3),
        "config_snapshot": job.config_snapshot,
        "benchmark_batch_id": (job.config_snapshot or {}).get("benchmark_batch_id"),
        "case_id": (job.config_snapshot or {}).get("case_id"),
        "depths": depths,
        "edges": edges,
        "nodes": node_items,
        "hitl_snapshots": hitl_snapshots,
        "last_event_id": last_event_id,
    }


@router.post("/{task_id}/start")
async def start_task(task_id: str, request: Request) -> dict[str, Any]:
    async with request.app.state.session_factory() as db:
        if await db.get(Job, task_id) is None:
            raise HTTPException(status_code=404, detail=f"任务不存在: {task_id}")
    request.app.state.engine.wake_up(task_id)
    return {"ok": True, "task_id": task_id, "status": "RUNNING"}


@router.post("/{task_id}/nodes/{node_id}/suspend")
async def suspend_task_node(task_id: str, node_id: str, body: SuspendRequest, request: Request) -> dict[str, Any]:
    return await suspend_node(
        task_id=task_id,
        node_id=node_id,
        reason=body.reason or "人工主动挂起",
        session_factory=request.app.state.session_factory,
        redis=request.app.state.redis,
        event_bus=request.app.state.event_bus,
        engine=request.app.state.engine,
        trigger="manual",
    )


@router.post("/{task_id}/resume")
async def resume_task_node(task_id: str, body: ResumeRequest, request: Request) -> dict[str, Any]:
    return await resume_node(
        task_id=task_id,
        req=body,
        session_factory=request.app.state.session_factory,
        redis=request.app.state.redis,
        event_bus=request.app.state.event_bus,
        engine=request.app.state.engine,
    )


@router.post("/{task_id}/inject_fault")
async def inject_fault(task_id: str, body: InjectFaultRequest, request: Request) -> dict[str, Any]:
    async with request.app.state.session_factory() as db:
        job = await db.get(Job, task_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"任务不存在: {task_id}")
        row_res = await db.execute(
            select(TaskNodeRow).where(
                TaskNodeRow.job_id == task_id, TaskNodeRow.node_id == body.node_id
            )
        )
        node_exists = row_res.scalar_one_or_none() is not None
        # Allow setting fault before DAG initialization only if preset will contain it; warn otherwise
    await set_fault(request.app.state.redis, task_id, body.node_id, body.mode)
    await request.app.state.event_bus.publish(
        task_id,
        "fault_injected",
        {"node_id": body.node_id, "mode": body.mode, "node_initialized": node_exists},
    )
    return {"ok": True, "node_id": body.node_id, "mode": body.mode}
