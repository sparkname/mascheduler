"""Standard JSON message envelope (§3.2)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

MsgType = Literal["REQ", "RESP", "CRITIC", "ERROR", "CONTROL"]


class TokenUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0

    @property
    def uncached_prompt_tokens(self) -> int:
        return max(0, self.prompt_tokens - self.cached_tokens)


class MessageEnvelope(BaseModel):
    schema_version: str = "1.0"
    msg_id: str = Field(default_factory=lambda: f"msg_{uuid4().hex[:8]}")
    trace_id: str = ""
    task_id: str = ""
    node_id: str = ""
    from_agent: str = ""
    to_agent: str = ""
    msg_type: MsgType = "REQ"
    payload: dict[str, Any] = Field(default_factory=dict)
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: int = 0
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).astimezone().isoformat()
    )
