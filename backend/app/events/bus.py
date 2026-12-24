"""Redis Stream event bus for SSE (§3.4, §5.1, §7).

Stream key: sse:stream:{task_id} (XADD MAXLEN ~ 10000)
Each entry stores: event=<type>, data=<json string>
Last-Event-ID semantics map natively to XREAD (returns IDs strictly greater than cursor).
"""
from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator

from redis.asyncio import Redis

logger = logging.getLogger(__name__)

STREAM_MAXLEN = 10000
PING_INTERVAL_SEC = 15.0


def stream_key(task_id: str) -> str:
    return f"sse:stream:{task_id}"


def format_sse(entry_id: str, event_type: str, data: dict[str, Any] | str) -> str:
    data_str = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    return f"id: {entry_id}\nevent: {event_type}\ndata: {data_str}\n\n"


class EventBus:
    def __init__(self, redis_client: Redis) -> None:
        self.redis = redis_client

    async def publish(self, task_id: str, event_type: str, payload: dict[str, Any]) -> str:
        merged = dict(payload)
        merged.setdefault("event", event_type)
        merged.setdefault("task_id", task_id)
        entry_id = await self.redis.xadd(
            stream_key(task_id),
            {"event": event_type, "data": json.dumps(merged, ensure_ascii=False)},
            maxlen=STREAM_MAXLEN,
            approximate=True,
        )
        return str(entry_id)

    @staticmethod
    def _decode_entry(entry_id: Any, fields: dict[Any, Any]) -> tuple[str, str, dict[str, Any]]:
        eid = entry_id.decode() if isinstance(entry_id, bytes) else str(entry_id)
        norm: dict[str, str] = {}
        for k, v in fields.items():
            ks = k.decode() if isinstance(k, bytes) else str(k)
            vs = v.decode() if isinstance(v, bytes) else str(v)
            norm[ks] = vs
        etype = norm.get("event", "message")
        try:
            data = json.loads(norm.get("data", "{}"))
        except json.JSONDecodeError:
            data = {"raw": norm.get("data", "")}
        return eid, etype, data

    async def replay_backlog(self, task_id: str, last_event_id: str = "0") -> list[tuple[str, str, dict[str, Any]]]:
        """Return historical events with ID strictly greater than last_event_id (0 => all)."""
        key = stream_key(task_id)
        if last_event_id in ("", "$"):
            # "$" means only new events from now on
            if last_event_id == "$":
                return []
            last_event_id = "0"
        min_id = "-" if last_event_id == "0" else f"({last_event_id}"
        try:
            entries = await self.redis.xrange(key, min=min_id, max="+", count=2000)
        except Exception as exc:
            logger.warning("XRange replay failed for %s: %s", task_id, exc)
            return []
        out = []
        for eid, fields in entries:
            eid_s, etype, data = self._decode_entry(eid, fields)
            if last_event_id != "0" and not self._is_greater(eid_s, last_event_id):
                continue
            out.append((eid_s, etype, data))
        return out

    @staticmethod
    def _is_greater(a: str, b: str) -> bool:
        def parts(s: str) -> tuple[int, int]:
            p = s.split("-")
            return int(p[0]), int(p[1]) if len(p) > 1 else 0
        return parts(a) > parts(b)

    async def subscribe(
        self,
        task_id: str,
        *,
        last_event_id: str = "0",
        ping_interval_sec: float = PING_INTERVAL_SEC,
    ) -> AsyncIterator[tuple[str | None, str, str | None]]:
        """Yield (entry_id, event_type, sse_text) tuples; sse_text=None for keepalive ping.

        We use non-blocking XRANGE loop + small sleep instead of blocking XREAD so multiple
        concurrent SSE consumers never starve each other and client disconnects clean up fast.
        """
        cursor = last_event_id if last_event_id not in ("", None) else "0"
        import asyncio

        backlog = await self.replay_backlog(task_id, cursor)
        for eid, etype, data in backlog:
            cursor = eid
            yield eid, etype, format_sse(eid, etype, data)

        key = stream_key(task_id)
        last_ping_mono = asyncio.get_event_loop().time()
        while True:
            try:
                # 5s block gives timely disconnect detection; emit : ping comment every ping_interval_sec
                block_ms = int(min(max(ping_interval_sec, 1.0), 5.0) * 1000)
                res = await self.redis.xread({key: cursor}, count=100, block=block_ms)
                got = False
                for _sname, entries in res or []:
                    for eid, fields in entries:
                        eid_s, etype, data = self._decode_entry(eid, fields)
                        cursor = eid_s
                        got = True
                        yield eid_s, etype, format_sse(eid_s, etype, data)
                now_mono = asyncio.get_event_loop().time()
                if not got and now_mono - last_ping_mono >= ping_interval_sec:
                    last_ping_mono = now_mono
                    yield None, "ping", ": ping\n\n"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("SSE stream read error for %s: %s", task_id, exc)
                await asyncio.sleep(1.0)
                yield None, "ping", ": ping\n\n"
