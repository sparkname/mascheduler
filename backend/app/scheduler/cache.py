"""Local result cache `llm:cache:{sha256}` (§4.4, TTL 24h).

Key = "llm:cache:" + SHA256(canonical_json(
    model, temperature, thinking_type, messages, upstream_fingerprints, context_version
))

Guarantees (§4.4):
- human edits goal_description / extra_constraints -> messages change -> key changes
- upstream artifact modified & rerun -> upstream_fingerprints change -> key changes
- cache hit only skips the LLM call, NEVER skips slot allocation or status reporting
- formal benchmark comparisons run with cache_enabled=False.
"""
from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from redis.asyncio import Redis

from app.core.config import AppSettings, get_settings
from app.schemas.dag import TaskNode

logger = logging.getLogger(__name__)


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def text_fingerprint(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def compute_upstream_fingerprints(
    upstream_outputs: dict[str, str] | None,
) -> dict[str, str]:
    """Map each upstream node_id to SHA256 of its artifact text (sorted by node_id)."""
    if not upstream_outputs:
        return {}
    return {
        nid: text_fingerprint(text)
        for nid, text in sorted(upstream_outputs.items(), key=lambda kv: kv[0])
    }


class ResultCache:
    def __init__(
        self,
        redis_client: Redis,
        *,
        settings: AppSettings | None = None,
        enabled: bool | None = None,
        ttl_sec: int | None = None,
    ) -> None:
        self.redis = redis_client
        self.settings = settings or get_settings()
        self.enabled = self.settings.cache_enabled if enabled is None else enabled
        self.ttl_sec = ttl_sec or self.settings.llm_cache_ttl_sec
        self.hits = 0
        self.misses = 0

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return self.hits / total if total else 0.0

    def build_key(
        self,
        *,
        model: str,
        temperature: float,
        thinking_type: str | bool,
        messages: list[dict[str, Any]],
        upstream_fingerprints: dict[str, str] | None = None,
        context_version: int = 1,
    ) -> str:
        if isinstance(thinking_type, bool):
            thinking_type = "enabled" if thinking_type else "disabled"
        payload = {
            "model": model,
            "temperature": float(temperature),
            "thinking_type": thinking_type,
            "messages": messages,
            "upstream_fingerprints": dict(
                sorted((upstream_fingerprints or {}).items())
            ),
            "context_version": int(context_version),
        }
        digest = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
        return f"llm:cache:{digest}"

    def build_node_key(
        self,
        node: TaskNode,
        messages: list[dict[str, Any]],
        *,
        model: str,
        temperature: float | None = None,
        upstream_texts: dict[str, str] | None = None,
        thinking_enabled: bool = False,
    ) -> str:
        return self.build_key(
            model=model,
            temperature=self.settings.temperature if temperature is None else temperature,
            thinking_type=thinking_enabled,
            messages=messages,
            upstream_fingerprints=compute_upstream_fingerprints(upstream_texts),
            context_version=node.context_version,
        )

    async def get(self, key: str) -> Any | None:
        if not self.enabled:
            self.misses += 1
            return None
        try:
            raw = await self.redis.get(key)
        except Exception as exc:
            logger.warning("ResultCache read error: %s", exc)
            self.misses += 1
            return None
        if raw is None:
            self.misses += 1
            return None
        self.hits += 1
        return json.loads(raw)

    async def set(self, key: str, value: Any, *, ttl_sec: int | None = None) -> None:
        if not self.enabled:
            return
        try:
            await self.redis.setex(
                key,
                ttl_sec or self.ttl_sec,
                json.dumps(value, ensure_ascii=False),
            )
        except Exception as exc:
            logger.warning("ResultCache write error: %s", exc)

    async def invalidate(self, key: str) -> None:
        await self.redis.delete(key)
