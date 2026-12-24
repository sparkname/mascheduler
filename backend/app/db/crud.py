"""Database CRUD helpers used by LLM client, agents, scheduler and API."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AgentReputationRow,
    ExecutionLog,
    Job,
    TaskNodeRow,
)
from app.schemas.envelope import TokenUsage


def _serialize_prompt(messages_or_text: Any) -> str:
    if isinstance(messages_or_text, str):
        return messages_or_text
    return json.dumps(messages_or_text, ensure_ascii=False)


async def create_job(
    db: AsyncSession,
    *,
    job_id: str,
    requirement: str,
    policy: str = "Ours",
    status: str = "PENDING",
    config_snapshot: dict | None = None,
) -> Job:
    job = Job(
        id=job_id,
        requirement=requirement,
        policy=policy,
        status=status,
        config_snapshot=config_snapshot,
    )
    db.add(job)
    await db.commit()
    return job


async def save_execution_log(
    db: AsyncSession,
    *,
    job_id: str | None,
    node_id: str | None = None,
    attempt_no: int = 1,
    agent_id: str | None = None,
    action: str = "LLM_CALL",
    prompt_text: str = "",
    response_text: str = "",
    verdict_json: dict | None = None,
    usage: TokenUsage | None = None,
    cost_yuan: float = 0.0,
    latency_ms: int = 0,
    envelope: dict | None = None,
) -> ExecutionLog:
    usage = usage or TokenUsage()
    log = ExecutionLog(
        job_id=job_id,
        node_id=node_id,
        attempt_no=attempt_no,
        agent_id=agent_id,
        action=action,
        prompt_text=prompt_text,
        response_text=response_text,
        verdict_json=verdict_json,
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        cached_tokens=usage.cached_tokens,
        cost_yuan=cost_yuan,
        latency_ms=latency_ms,
        envelope_json=envelope,
    )
    db.add(log)

    # 同步累计到顶层 Job 的 total_tokens 与 cost_yuan（若对应 Job 存在）
    if job_id:
        job = await db.get(Job, job_id)
        if job is not None:
            job.total_tokens = (job.total_tokens or 0) + usage.total_tokens
            job.cost_yuan = round((job.cost_yuan or 0.0) + cost_yuan, 8)

    await db.commit()
    return log


async def upsert_node_row(
    db: AsyncSession,
    *,
    job_id: str,
    definition: dict[str, Any],
    status: str | None = None,
) -> TaskNodeRow:
    node_id = definition["node_id"]
    res = await db.execute(
        select(TaskNodeRow).where(
            TaskNodeRow.job_id == job_id,
            TaskNodeRow.node_id == node_id,
        )
    )
    row = res.scalar_one_or_none()
    if row is None:
        row = TaskNodeRow(
            job_id=job_id,
            node_id=node_id,
            definition_json=definition,
            status=status or definition.get("status", "PENDING"),
            retry_count=definition.get("retry_count", 0),
            context_version=definition.get("context_version", 1),
            row_version=definition.get("row_version", 1),
            assigned_agent_id=definition.get("assigned_agent_id"),
        )
        db.add(row)
    else:
        row.definition_json = definition
        if status:
            row.status = status
        row.row_version = (row.row_version or 1) + 1
    await db.commit()
    return row


async def upsert_reputation(
    db: AsyncSession,
    *,
    agent_id: str,
    role: str,
    reputation: float,
    ewma_score: float,
    success_cnt: int,
    fail_cnt: int,
) -> AgentReputationRow:
    row = await db.get(AgentReputationRow, agent_id)
    if row is None:
        row = AgentReputationRow(agent_id=agent_id, role=role)
        db.add(row)
    row.reputation = reputation
    row.ewma_score = ewma_score
    row.success_cnt = success_cnt
    row.fail_cnt = fail_cnt
    row.updated_at = datetime.now().astimezone().replace(tzinfo=None)
    await db.commit()
    return row
