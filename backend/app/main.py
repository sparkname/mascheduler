"""FastAPI application entrypoint and lifecycle management."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import health
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.db.session import create_redis_client, create_session_factory, create_engine
from app.llm.deepseek_client import LLMClient
from app.llm.embedding import EmbeddingClient


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging("INFO")
    settings = get_settings()
    app.state.settings = settings

    engine = create_engine(settings.database_url)
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)

    redis_client = create_redis_client(settings.redis_url)
    app.state.redis = redis_client

    app.state.llm_client = LLMClient(
        settings, session_factory=app.state.session_factory
    )
    app.state.embedding_client = EmbeddingClient(settings, redis_client=redis_client)

    yield

    # Graceful shutdown
    try:
        await redis_client.aclose()
    except Exception:
        pass
    await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="MAS Scheduler - Multi-Agent Dynamic Task Scheduling System",
        version="0.1.0",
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
    return app


app = create_app()
