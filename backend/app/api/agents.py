"""Agent pool live metrics endpoint GET /api/agents (§7)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import select

from app.agents.catalog import default_agent_specs
from app.db.models import TaskNodeRow
from app.schemas.dag import NodeStatus

router = APIRouter()


@router.get("")
async def list_agents(request: Request) -> list[dict[str, Any]]:
    engine = request.app.state.engine
    sm = engine.slot_manager
    specs = default_agent_specs()
    used_map = await sm.used_slots_many([aid for aid, _ in specs])

    async with request.app.state.session_factory() as db:
        rows = (
            (
                await db.execute(
                    select(TaskNodeRow).where(TaskNodeRow.status == NodeStatus.RUNNING.value)
                )
            )
            .scalars()
            .all()
        )
    # Only nodes with a live in-memory running coroutine in THIS engine process count as executing
    live_running_keys: set[tuple[str, str]] = set()
    for tid, rt in getattr(engine, "runtimes", {}).items():
        for nid, t in (rt.running_tasks or {}).items():
            if t is not None and not t.done():
                live_running_keys.add((tid, nid))

    current_map: dict[str, str] = {}
    for r in rows:
        if r.assigned_agent_id and (r.job_id, r.node_id) in live_running_keys:
            # Prefer most recently updated if multiple slots share an instance
            current_map.setdefault(r.assigned_agent_id, r.node_id)
    # Also reflect cooperative-cancellation pending / newly scheduled tasks tracked via engine runtime node objects
    for rt in getattr(engine, "runtimes", {}).values():
        for n in getattr(rt, "nodes", {}).values():
            if getattr(n, "status", None) == NodeStatus.RUNNING and getattr(n, "assigned_agent_id", None):
                aid = n.assigned_agent_id
                if aid not in current_map and n.node_id in getattr(rt, "running_tasks", {}):
                    current_map[aid] = n.node_id

    out: list[dict[str, Any]] = []
    for aid, spec in specs:
        st = engine.rep_tracker.get_state(aid, spec.role)
        out.append(
            {
                "agent_id": aid,
                "role": spec.role,
                "tags": spec.core_tags,
                "aux_tags": spec.aux_tags,
                "max_slots": spec.max_slots,
                "used_slots": used_map.get(aid, 0),
                "reputation": round(st.reputation, 4),
                "success_rate": round(st.success_rate, 4),
                "success_cnt": st.success_cnt,
                "fail_cnt": st.fail_cnt,
                "current_node_id": current_map.get(aid),
            }
        )
    return out
