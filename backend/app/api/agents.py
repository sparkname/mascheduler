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
    current_map = {r.assigned_agent_id: r.node_id for r in rows if r.assigned_agent_id}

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
