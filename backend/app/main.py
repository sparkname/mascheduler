"""FastAPI application entrypoint, lifecycle and SPA static hosting."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import agents, benchmark, debug_page, events, health, tasks
from app.benchmark.service import BenchmarkBatchManager
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.db.session import create_engine, create_redis_client, create_session_factory
from app.events.bus import EventBus
from app.llm.deepseek_client import LLMClient
from app.llm.embedding import EmbeddingClient
from app.sandbox import SandboxRunner
from app.scheduler.engine import SchedulerEngine

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging("INFO")
    import logging

    logging.getLogger(__name__).info("MAS Scheduler starting")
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
    if settings.resume_incomplete_jobs:
        try:
            await scheduler.resume_incomplete_jobs()
        except Exception as exc:
            import logging

            logging.getLogger(__name__).warning("Resume incomplete jobs failed: %s", exc)

    app.state.benchmark_manager = BenchmarkBatchManager(
        settings=settings,
        session_factory=session_factory,
        engine=scheduler,
        llm=llm_client,
    )

    yield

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
        version="0.4.0",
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
    app.include_router(benchmark.router, prefix="/api/benchmark", tags=["benchmark"])
    app.include_router(debug_page.router)

    if (FRONTEND_DIST / "assets").exists():
        app.mount(
            "/assets",
            StaticFiles(directory=str(FRONTEND_DIST / "assets")),
            name="assets",
        )

    # SPA history-mode fallback: / and /benchmark serve built Vue app when dist exists.
    # Registered LAST so /api/* and /debug keep priority.
    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str, request: Request):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API route not found")
        dist_index = FRONTEND_DIST / "index.html"
        if dist_index.exists():
            return FileResponse(str(dist_index))
        return {
            "message": "Vue frontend dist not built yet. Run `npm run build` in frontend/ (dev server: http://127.0.0.1:5173)",
            "debug_page": "/debug",
            "docs": "/docs",
        }

    return app


app = create_app()
