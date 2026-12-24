"""Redis Lua atomic slot lock + watchdog lease renewal (§4.3, §3.4).

Key layout:
- agent:slots:{agent_id}  ZSET member=lock_token score=expire_at_ms
- agent:hb:{agent_id}     String TTL 15s instance heartbeat

Every acquisition first ZREMRANGEBYSCORE cleans expired tokens atomically inside Lua,
so a crashed worker's residual slots self-heal and 20 concurrent callers can never
over-subscribe a 4-slot pool.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any

from redis.asyncio import Redis

from app.core.config import AppSettings, get_settings

logger = logging.getLogger(__name__)

ACQUIRE_SLOT_LUA = """
-- KEYS[1]: agent:slots:{agent_id}
-- ARGV[1]: now_ms, ARGV[2]: lease_ms, ARGV[3]: max_slots, ARGV[4]: token
redis.call('ZREMRANGEBYSCORE', KEYS[1], 0, ARGV[1])
local used = redis.call('ZCARD', KEYS[1])
if tonumber(used) < tonumber(ARGV[3]) then
    redis.call('ZADD', KEYS[1], tonumber(ARGV[1]) + tonumber(ARGV[2]), ARGV[4])
    redis.call('EXPIRE', KEYS[1], 600)
    return 1
end
return 0
"""

RELEASE_SLOT_LUA = """
-- KEYS[1]: agent:slots:{agent_id}, ARGV[1]: token
return redis.call('ZREM', KEYS[1], ARGV[1])
"""

RENEW_SLOT_LUA = """
-- KEYS[1]: agent:slots:{agent_id}, ARGV[1]: now_ms, ARGV[2]: lease_ms, ARGV[3]: token
-- Only renew if token still exists (avoid resurrecting an already-released token)
local score = redis.call('ZSCORE', KEYS[1], ARGV[3])
if score then
    redis.call('ZADD', KEYS[1], tonumber(ARGV[1]) + tonumber(ARGV[2]), ARGV[3])
    redis.call('EXPIRE', KEYS[1], 600)
    return 1
end
return 0
"""

COUNT_USED_LUA = """
-- KEYS[1]: agent:slots:{agent_id}, ARGV[1]: now_ms
redis.call('ZREMRANGEBYSCORE', KEYS[1], 0, ARGV[1])
local used = redis.call('ZCARD', KEYS[1])
if used > 0 then
    redis.call('EXPIRE', KEYS[1], 600)
end
return used
"""

CLEAR_SLOTS_LUA = """
return redis.call('DEL', KEYS[1])
"""


def _slot_namespace() -> str:
    """Optional namespace for isolated benchmark workers (empty = production keys)."""
    import os

    return os.environ.get("MASCHEDULER_SLOT_NS", "").strip()


def slot_key(agent_id: str) -> str:
    ns = _slot_namespace()
    return f"agent:slots:{ns}:{agent_id}" if ns else f"agent:slots:{agent_id}"


def hb_key(agent_id: str) -> str:
    ns = _slot_namespace()
    return f"agent:hb:{ns}:{agent_id}" if ns else f"agent:hb:{agent_id}"


class SlotManager:
    def __init__(
        self,
        redis_client: Redis,
        *,
        settings: AppSettings | None = None,
        default_max_slots: int | None = None,
        default_lease_sec: int | None = None,
    ) -> None:
        self.redis = redis_client
        self.settings = settings or get_settings()
        self.default_max_slots = default_max_slots or self.settings.agent_slots
        self.default_lease_sec = default_lease_sec or self.settings.slot_lease_sec

    @staticmethod
    def _now_ms() -> int:
        return int(time.time() * 1000)

    async def acquire(
        self,
        agent_id: str,
        token: str | None = None,
        *,
        max_slots: int | None = None,
        lease_sec: float | None = None,
        now_ms: int | None = None,
    ) -> str | None:
        """Atomically try to acquire a slot; returns token on success else None."""
        token = token or f"tok_{uuid.uuid4().hex[:12]}"
        ms = self._now_ms() if now_ms is None else now_ms
        limit = self.default_max_slots if max_slots is None else max_slots
        lease_ms = int((self.default_lease_sec if lease_sec is None else lease_sec) * 1000)
        ok = await self.redis.eval(
            ACQUIRE_SLOT_LUA, 1, slot_key(agent_id), ms, lease_ms, limit, token
        )
        return token if int(ok) == 1 else None

    async def release(self, agent_id: str, token: str) -> bool:
        removed = await self.redis.eval(RELEASE_SLOT_LUA, 1, slot_key(agent_id), token)
        return int(removed) == 1

    async def renew(
        self,
        agent_id: str,
        token: str,
        *,
        lease_sec: float | None = None,
        now_ms: int | None = None,
    ) -> bool:
        ms = self._now_ms() if now_ms is None else now_ms
        lease_ms = int((self.default_lease_sec if lease_sec is None else lease_sec) * 1000)
        ok = await self.redis.eval(
            RENEW_SLOT_LUA, 1, slot_key(agent_id), ms, lease_ms, token
        )
        return int(ok) == 1

    async def used_slots(self, agent_id: str, *, now_ms: int | None = None) -> int:
        ms = self._now_ms() if now_ms is None else now_ms
        used = await self.redis.eval(COUNT_USED_LUA, 1, slot_key(agent_id), ms)
        return int(used)

    async def used_slots_many(self, agent_ids: list[str]) -> dict[str, int]:
        results = await asyncio.gather(*(self.used_slots(a) for a in agent_ids))
        return dict(zip(agent_ids, results))

    async def free_slots(
        self, agent_id: str, *, max_slots: int | None = None
    ) -> int:
        limit = self.default_max_slots if max_slots is None else max_slots
        return max(0, limit - await self.used_slots(agent_id))

    async def clear(self, agent_id: str) -> None:
        await self.redis.eval(CLEAR_SLOTS_LUA, 1, slot_key(agent_id))

    # --- Instance heartbeat (§3.4 agent:hb:{agent_id}, TTL 15s) ---
    async def heartbeat(self, agent_id: str, ttl_sec: int = 15) -> None:
        await self.redis.set(hb_key(agent_id), str(self._now_ms()), ex=ttl_sec)

    async def is_online(self, agent_id: str) -> bool:
        return bool(await self.redis.exists(hb_key(agent_id)))


class SlotWatchdog:
    """Background coroutine renewing leases of still-running slots every interval_sec.

    Defaults: lease 180s, interval 30s (§4.3). Both configurable for tests.
    """

    def __init__(
        self,
        slot_manager: SlotManager,
        *,
        interval_sec: float = 30.0,
        lease_sec: float | None = None,
    ) -> None:
        self.sm = slot_manager
        self.interval_sec = interval_sec
        self.lease_sec = lease_sec
        # key -> (agent_id, token, lease_sec_override)
        self._active: dict[tuple[str, str], tuple[str, str, float | None]] = {}
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self.renew_count = 0

    def track(self, agent_id: str, token: str, *, lease_sec: float | None = None) -> None:
        self._active[(agent_id, token)] = (agent_id, token, lease_sec)

    def untrack(self, agent_id: str, token: str) -> None:
        self._active.pop((agent_id, token), None)

    @property
    def tracked_count(self) -> int:
        return len(self._active)

    async def tick(self) -> int:
        """Renew all currently tracked tokens once; returns renewed count."""
        if not self._active:
            return 0
        snapshot = list(self._active.values())
        results = await asyncio.gather(
            *(
                self.sm.renew(aid, tok, lease_sec=lease_override or self.lease_sec)
                for aid, tok, lease_override in snapshot
            )
        )
        renewed = sum(1 for r in results if r)
        self.renew_count += renewed
        return renewed

    async def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.interval_sec
                )
            except asyncio.TimeoutError:
                pass
            if self._stop_event.is_set():
                break
            try:
                await self.tick()
            except Exception as exc:
                logger.warning("SlotWatchdog tick failed: %s", exc)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run(), name="slot-watchdog")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()
            self._task = None

    async def release_and_untrack(self, agent_id: str, token: str) -> bool:
        self.untrack(agent_id, token)
        return await self.sm.release(agent_id, token)

    async def release_tracked(self, tokens: list[tuple[str, str]]) -> None:
        for aid, tok in tokens:
            await self.release_and_untrack(aid, tok)
