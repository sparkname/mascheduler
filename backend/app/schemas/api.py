"""API request/response schemas shared by REST endpoints (§7)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class CreateTaskRequest(BaseModel):
    requirement: str = Field(min_length=1)
    policy: str = "Ours"
    weights_override: dict[str, float] | None = None
    auto_start: bool = True
    preset_dag_id: str | None = None
    preset_dag: dict | None = None
    auto_hitl: bool | None = None
    cache_enabled: bool | None = None
    max_concurrency: int | None = None


class CreateTaskResponse(BaseModel):
    task_id: str
    status: str


class ResumeRequest(BaseModel):
    node_id: str
    goal_description: str | None = None
    extra_constraints: str | None = None
    manual_agent_id: str | None = None
    model_tier: Literal["main", "pro", "light"] | None = None
    extra_timeout_sec: int | None = None
    force_rerun_downstream: bool = False


class SuspendRequest(BaseModel):
    reason: str = "人工主动挂起"


class InjectFaultRequest(BaseModel):
    node_id: str
    mode: str = "always_fail_tests"


class HealthResponse(BaseModel):
    mysql: bool
    redis: bool
    deepseek_key: bool
    siliconflow_key: bool
    docker_sandbox: bool
