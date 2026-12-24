"""SSE endpoint GET /api/tasks/{task_id}/events (§5.1, §7)."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from app.events.bus import EventBus

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/{task_id}/events")
async def task_events(
    task_id: str,
    request: Request,
    last_event_id: str | None = Query(default=None, description="显式指定起始 Last-Event-ID，默认 0 重放全部历史事件"),
) -> StreamingResponse:
    # Browser EventSource sends Last-Event-ID header automatically on reconnect.
    header_last_id = request.headers.get("last-event-id")
    cursor = header_last_id or last_event_id or "0"

    bus = EventBus(request.app.state.redis)
    ping_sec = float(getattr(request.app.state, "sse_ping_interval_sec", 15.0))

    async def event_generator():
        async for _eid, _etype, sse_text in bus.subscribe(
            task_id, last_event_id=cursor, ping_interval_sec=ping_sec
        ):
            if await request.is_disconnected():
                break
            if sse_text is not None:
                yield sse_text

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
