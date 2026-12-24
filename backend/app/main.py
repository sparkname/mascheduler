"""FastAPI application entrypoint and lifecycle management."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import agents, debug_page, events, health, tasks
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.db.session import create_engine, create_redis_client, create_session_factory
from app.events.bus import EventBus
from app.llm.deepseek_client import LLMClient
from app.llm.embedding import EmbeddingClient
from app.sandbox import SandboxRunner
from app.scheduler.engine import SchedulerEngine


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging("INFO")
    settings = get_settings()
    app.state.settings = settings

    engine = create_engine(settings.database_url)
    app.state.engine_db = engine
    session_factory = create_session_factory(engine)
    app.state.session_factory = session_factory

    redis_client = create_redis_client(settings.redis_url)
    app.state.redis = redis_client
    app.state.event_bus = EventBus(redis_client)
    app.state.sse_ping_interval_sec = 15.0

    llm_client = LLMClient(settings, session_factory=session_factory)
    embedding_client = EmbeddingClient(settings, redis_client=redis_client)
    app.state.llm_client = llm_client
    app.state.embedding_client = embedding_client
    app.state.sandbox = SandboxRunner(settings)

    scheduler = SchedulerEngine(
        settings=settings,
        session_factory=session_factory,
        redis_client=redis_client,
        llm_client=llm_client,
        embedding_client=embedding_client,
        sandbox=app.state.sandbox,
    )
    app.state.engine = scheduler
    await scheduler.start()

    yield

    # Graceful shutdown: cancel running jobs, release slots & heartbeats, close pools
    try:
        await scheduler.stop()
    except Exception:
        pass
    try:
        await redis_client.aclose()
    except Exception:
        pass
    await engine.dispose()
    import gc

    gc.collect()


def create_app() -> FastAPI:
    app = FastAPI(
        title="MAS Scheduler - Multi-Agent Dynamic Task Scheduling System",
        version="0.3.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(health.router, prefix="/api")
    app.include_router(tasks.router, prefix="/api/tasks", tags=["tasks"])
    app.include_router(events.router, prefix="/api/tasks", tags=["events"])
    app.include_router(agents.router, prefix="/api/agents", tags=["agents"])
    app.include_router(debug_page.router)
    return app


app = create_app()
