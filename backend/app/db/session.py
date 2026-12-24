"""Database async engine/session and Redis client factories."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from redis.asyncio import Redis

from app.core.config import AppSettings


def create_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def create_redis_client(redis_url: str, decode_responses: bool = True) -> Redis:
    # socket_timeout must exceed XREAD block timeout to avoid spurious read timeouts on idle streams
    return Redis.from_url(
        redis_url,
        decode_responses=decode_responses,
        socket_timeout=60,
        socket_connect_timeout=10,
    )


def build_engine_from_settings(settings: AppSettings) -> AsyncEngine:
    return create_engine(settings.database_url)
