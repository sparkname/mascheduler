"""Health check endpoint (§7 GET /api/health)."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from sqlalchemy import text

from app.schemas.api import HealthResponse

router = APIRouter(tags=["health"])


async def check_mysql(app) -> bool:
    try:
        async with app.state.session_factory() as session:
            await asyncio.wait_for(session.execute(text("SELECT 1")), timeout=3.0)
        return True
    except Exception:
        return False


async def check_redis(app) -> bool:
    try:
        return bool(await asyncio.wait_for(app.state.redis.ping(), timeout=3.0))
    except Exception:
        return False


async def check_docker_sandbox() -> bool:
    """Check Docker daemon reachability (sandbox image built in Step 3)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "info",
            "--format",
            "{{.ServerVersion}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, _ = await asyncio.wait_for(proc.communicate(), timeout=8.0)
        return proc.returncode == 0
    except Exception:
        return False


@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    settings = request.app.state.settings
    mysql_ok, redis_ok, docker_ok = await asyncio.gather(
        check_mysql(request.app),
        check_redis(request.app),
        check_docker_sandbox(),
    )
    return HealthResponse(
        mysql=mysql_ok,
        redis=redis_ok,
        deepseek_key=settings.main_chat_key_ready,
        siliconflow_key=settings.has_siliconflow_key,
        docker_sandbox=docker_ok,
    )
