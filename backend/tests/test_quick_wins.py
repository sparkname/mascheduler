"""Regression tests for Quick Win / recovery hardening (no cloud LLM calls)."""
from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from app.core.config import AppSettings
from app.core.exceptions import SandboxUnavailableError
from app.db.crud import create_job, save_execution_log
from app.db.models import Job
from app.db.node_repo import upsert_node_state
from app.db.session import create_engine, create_session_factory
from app.hitl.service import suspend_node
from app.sandbox import SandboxRunner
from app.schemas.api import CreateTaskRequest, ResumeRequest
from app.schemas.dag import NodeStatus, TaskNode
from app.schemas.envelope import TokenUsage
from app.events.bus import EventBus
from app.main import create_app


def test_create_task_request_rejects_empty_and_unknown_policy():
    with pytest.raises(ValidationError):
        CreateTaskRequest(requirement="   ")
    with pytest.raises(ValidationError):
        CreateTaskRequest(requirement="ok", policy="UnknownPolicy")
    with pytest.raises(ValidationError):
        CreateTaskRequest(requirement="x" * 4001)
    ok = CreateTaskRequest(requirement="  实现限流器  ", policy="Ours")
    assert ok.requirement == "实现限流器"


def test_resume_request_timeout_bounds():
    with pytest.raises(ValidationError):
        ResumeRequest(node_id="B", extra_timeout_sec=5)
    body = ResumeRequest(node_id="B", extra_timeout_sec=180)
    assert body.extra_timeout_sec == 180


@pytest.mark.asyncio
async def test_sandbox_docker_mode_does_not_fallback_to_local(monkeypatch):
    settings = AppSettings(sandbox_mode="docker")
    runner = SandboxRunner(settings)
    monkeypatch.setattr(runner, "_probe_docker_cached", lambda: False)
    with pytest.raises(SandboxUnavailableError):
        await runner.run({"solution.py": "x = 1\n"})


@pytest.mark.asyncio
async def test_suspend_terminal_node_returns_409():
    app = create_app()
    async with app.router.lifespan_context(app):
        sf = app.state.session_factory
        redis = app.state.redis
        bus = EventBus(redis)
        task_id = f"job_term_{uuid.uuid4().hex[:8]}"
        async with sf() as db:
            await create_job(db, job_id=task_id, requirement="terminal suspend")
            node = TaskNode(
                node_id="A",
                title="A",
                goal_description="done",
                status=NodeStatus.FAILED,
            )
            await upsert_node_state(db, task_id, node)

        from fastapi import HTTPException

        with pytest.raises(HTTPException) as ei:
            await suspend_node(
                task_id=task_id,
                node_id="A",
                reason="should reject",
                session_factory=sf,
                redis=redis,
                event_bus=bus,
                engine=app.state.engine,
                trigger="manual",
            )
        assert ei.value.status_code == 409


@pytest.mark.asyncio
async def test_job_token_atomic_increment():
    settings_url = None
    from app.core.config import get_settings

    settings_url = get_settings().database_url
    engine = create_engine(settings_url)
    sf = create_session_factory(engine)
    job_id = f"job_tok_{uuid.uuid4().hex[:8]}"
    try:
        async with sf() as db:
            await create_job(db, job_id=job_id, requirement="token acc")
        async with sf() as db:
            await save_execution_log(
                db,
                job_id=job_id,
                usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                cost_yuan=0.12,
            )
        async with sf() as db:
            await save_execution_log(
                db,
                job_id=job_id,
                usage=TokenUsage(prompt_tokens=3, completion_tokens=2, total_tokens=5),
                cost_yuan=0.03,
            )
        async with sf() as db:
            job = await db.get(Job, job_id)
            assert job is not None
            assert job.total_tokens == 20
            assert job.cost_yuan == pytest.approx(0.15)
    finally:
        await engine.dispose()
