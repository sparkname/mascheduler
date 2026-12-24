"""Persistence mapping between TaskNode Pydantic model and task_nodes table."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Job, TaskNodeRow
from app.schemas.dag import JobStatus, NodeStatus, TaskNode


def row_to_node(row: TaskNodeRow) -> TaskNode:
    data = dict(row.definition_json or {})
    data["status"] = row.status
    data["assigned_agent_id"] = row.assigned_agent_id
    data["retry_count"] = row.retry_count
    data["context_version"] = row.context_version
    data["row_version"] = row.row_version
    return TaskNode.model_validate(data)


def _naive_now() -> datetime:
    return datetime.now().astimezone().replace(tzinfo=None)


async def upsert_node_state(
    db: AsyncSession,
    job_id: str,
    node: TaskNode,
    *,
    output_json: dict[str, Any] | None = None,
    snapshot_json: dict[str, Any] | None = None,
    commit: bool = True,
) -> TaskNodeRow:
    res = await db.execute(
        select(TaskNodeRow).where(
            TaskNodeRow.job_id == job_id, TaskNodeRow.node_id == node.node_id
        )
    )
    row = res.scalar_one_or_none()
    now = _naive_now()
    if row is None:
        row = TaskNodeRow(
            job_id=job_id,
            node_id=node.node_id,
            started_at=now if node.status == NodeStatus.RUNNING else None,
        )
        db.add(row)

    if node.status == NodeStatus.RUNNING and row.started_at is None:
        row.started_at = now
    if node.status in (NodeStatus.SUCCESS, NodeStatus.FAILED, NodeStatus.SKIPPED, NodeStatus.WAITING_HUMAN):
        row.finished_at = now

    prev_row_ver = row.row_version or 0
    node.row_version = max(node.row_version, prev_row_ver) + 1 if prev_row_ver else node.row_version

    row.definition_json = node.model_dump(mode="json")
    row.status = node.status.value
    row.assigned_agent_id = node.assigned_agent_id
    row.retry_count = node.retry_count
    row.context_version = node.context_version
    row.row_version = node.row_version
    row.hitl_reason = node.hitl_reason
    if output_json is not None:
        row.output_json = output_json
    if snapshot_json is not None:
        row.snapshot_json = snapshot_json
    elif row.snapshot_json is not None:
        row.snapshot_json = row.snapshot_json

    if commit:
        await db.commit()
    return row


async def cas_update_node_status(
    db: AsyncSession,
    job_id: str,
    node_id: str,
    expected_status: str,
    node: TaskNode,
) -> bool:
    """Atomic CAS UPDATE ... WHERE status = expected_status (§5.2, §5.3)."""
    res = await db.execute(
        update(TaskNodeRow)
        .where(
            TaskNodeRow.job_id == job_id,
            TaskNodeRow.node_id == node_id,
            TaskNodeRow.status == expected_status,
        )
        .values(
            status=node.status.value,
            definition_json=node.model_dump(mode="json"),
            retry_count=node.retry_count,
            context_version=node.context_version,
            row_version=node.row_version + 1,
            assigned_agent_id=node.assigned_agent_id,
            hitl_reason=node.hitl_reason,
        )
    )
    return int(res.rowcount or 0) == 1


async def load_nodes(db: AsyncSession, task_id: str) -> dict[str, TaskNode]:
    rows = (
        (await db.execute(select(TaskNodeRow).where(TaskNodeRow.job_id == task_id)))
        .scalars()
        .all()
    )
    return {r.node_id: row_to_node(r) for r in rows}


async def load_node_rows(db: AsyncSession, task_id: str) -> dict[str, TaskNodeRow]:
    rows = (
        (await db.execute(select(TaskNodeRow).where(TaskNodeRow.job_id == task_id)))
        .scalars()
        .all()
    )
    return {r.node_id: r for r in rows}


async def load_upstream_outputs(
    db: AsyncSession, task_id: str, node: TaskNode
) -> dict[str, dict[str, Any]]:
    rows = await load_node_rows(db, task_id)
    job = await db.get(Job, task_id)
    out: dict[str, dict[str, Any]] = {
        "__root__": {"summary": job.requirement} if job is not None else {}
    }
    for dep in node.depends_on:
        r = rows.get(dep)
        if r is not None and r.output_json is not None and r.status in (
            NodeStatus.SUCCESS.value,
            NodeStatus.SKIPPED.value,
        ):
            out[dep] = r.output_json
    return out


async def update_job_status(
    session_factory: async_sessionmaker[AsyncSession],
    task_id: str,
    status: JobStatus,
    *,
    finished: bool = False,
) -> None:
    async with session_factory() as db:
        job = await db.get(Job, task_id)
        if job is None:
            return
        job.status = status.value
        if finished:
            job.finished_at = _naive_now()
        await db.commit()
