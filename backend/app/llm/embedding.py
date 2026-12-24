"""SiliconFlow BAAI/bge-m3 Embedding client with Redis SHA256 cache (§2.4, §4.2)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
from typing import Any

from openai import APITimeoutError, APIConnectionError, AsyncOpenAI, RateLimitError
from redis.asyncio import Redis
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from app.core.config import AppSettings, get_settings
from app.core.exceptions import ConfigurationError

logger = logging.getLogger(__name__)

EMB_RETRY_EXCEPTIONS = (APITimeoutError, APIConnectionError, RateLimitError)


class EmbeddingClient:
    def __init__(
        self,
        settings: AppSettings | None = None,
        *,
        client: AsyncOpenAI | None = None,
        redis_client: Redis | None = None,
        retry_initial_sec: float = 1.0,
        retry_max_sec: float = 16.0,
        max_concurrency: int = 8,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client
        self.redis = redis_client
        self.retry_initial_sec = retry_initial_sec
        self.retry_max_sec = retry_max_sec
        self._semaphore = asyncio.Semaphore(max_concurrency)

    def _get_client(self) -> AsyncOpenAI:
        if self._client is None:
            if not self.settings.has_siliconflow_key:
                raise ConfigurationError(
                    "SILICONFLOW_API_KEY 未配置（或为占位符），无法调用硅基流动 bge-m3 Embedding"
                )
            self._client = AsyncOpenAI(
                api_key=self.settings.siliconflow_api_key,
                base_url=self.settings.siliconflow_base_url,
                timeout=60.0,
                max_retries=0,
            )
        return self._client

    def _cache_key(self, text: str) -> str:
        digest = hashlib.sha256(
            f"{self.settings.embedding_model}\n{text}".encode("utf-8")
        ).hexdigest()
        return f"emb:cache:{digest}"

    async def embed(self, text: str) -> list[float]:
        key = self._cache_key(text)
        if self.redis is not None and self.settings.cache_enabled:
            try:
                cached = await self.redis.get(key)
                if cached is not None:
                    return json.loads(cached)
            except Exception as exc:
                logger.warning("Embedding Redis cache read failed, fallback to API: %s", exc)

        client = self._get_client()
        async with self._semaphore:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self.settings.http_retry_times),
                wait=wait_exponential_jitter(
                    multiplier=self.retry_initial_sec, max=self.retry_max_sec
                ),
                retry=retry_if_exception_type(EMB_RETRY_EXCEPTIONS),
                reraise=True,
            ):
                with attempt:
                    resp = await client.embeddings.create(
                        model=self.settings.embedding_model,
                        input=[text],
                    )
        vector: list[float] = list(resp.data[0].embedding)

        if self.redis is not None and self.settings.cache_enabled:
            try:
                await self.redis.setex(
                    key, self.settings.emb_cache_ttl_sec, json.dumps(vector)
                )
            except Exception as exc:
                logger.warning("Embedding Redis cache write failed: %s", exc)
        return vector

    async def embed_many(self, texts: list[str]) -> list[list[float]]:
        return [await self.embed(t) for t in texts]

    @staticmethod
    def cosine_similarity(a: list[float], b: list[float]) -> float:
        if not a or not b or len(a) != len(b):
            return 0.0
        dot = sum(x * y for x, y in zip(a, b))
        na = math.sqrt(sum(x * x for x in a))
        nb = math.sqrt(sum(y * y for y in b))
        if na == 0.0 or nb == 0.0:
            return 0.0
        return dot / (na * nb)

    @classmethod
    def similarity_01(cls, a: list[float], b: list[float]) -> float:
        """Map cosine similarity from [-1, 1] into [0, 1] (§4.2 Sem)."""
        return (cls.cosine_similarity(a, b) + 1.0) / 2.0
