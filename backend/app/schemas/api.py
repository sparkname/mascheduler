"""API request/response schemas shared by REST endpoints (§7)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class CreateTaskRequest(BaseModel):
    requirement: str = Field(min_length=1, max_length=4000)
    policy: Literal["B1", "B2", "B3", "Ours"] = "Ours"
    weights_override: dict[str, float] | None = None
    auto_start: bool = True
    preset_dag_id: str | None = Field(default=None, max_length=64)
    preset_dag: dict | None = None
    auto_hitl: bool | None = None
    cache_enabled: bool | None = None
    max_concurrency: int | None = Field(default=None, ge=1, le=8)

    @field_validator("requirement")
    @classmethod
    def strip_requirement(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("requirement 不能为空")
        return text


class CreateTaskResponse(BaseModel):
    task_id: str
    status: str


class ResumeRequest(BaseModel):
    node_id: str = Field(min_length=1, max_length=128)
    goal_description: str | None = Field(default=None, max_length=4000)
    extra_constraints: str | None = Field(default=None, max_length=4000)
    manual_agent_id: str | None = Field(default=None, max_length=64)
    model_tier: Literal["main", "pro", "light"] | None = None
    extra_timeout_sec: int | None = Field(default=None, ge=20, le=600)
    force_rerun_downstream: bool = False


class SuspendRequest(BaseModel):
    reason: str = Field(default="人工主动挂起", max_length=500)


class InjectFaultRequest(BaseModel):
    node_id: str = Field(min_length=1, max_length=128)
    mode: str = Field(default="always_fail_tests", max_length=64)


class HealthResponse(BaseModel):
    mysql: bool
    redis: bool
    deepseek_key: bool
    siliconflow_key: bool
    docker_sandbox: bool
