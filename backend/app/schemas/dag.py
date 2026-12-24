"""Strongly-typed DAG Pydantic models (§3.1)."""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class NodeStatus(str, Enum):
    PENDING = "PENDING"
    READY = "READY"
    RUNNING = "RUNNING"
    WAITING_HUMAN = "WAITING_HUMAN"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class JobStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    WAITING_HUMAN = "WAITING_HUMAN"
    SUCCESS = "SUCCESS"
    PARTIAL_SUCCESS = "PARTIAL_SUCCESS"
    FAILED = "FAILED"


class TaskNode(BaseModel):
    node_id: str
    title: str
    goal_description: str
    required_tags: list[str] = Field(default_factory=list)
    aux_tags: list[str] = Field(default_factory=list)
    preferred_role: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    extra_constraints: str = ""
    manual_agent_id: str | None = None
    model_tier: Literal["main", "pro", "light"] = "main"
    max_retries: int = 3
    retry_count: int = 0
    timeout_sec: int = 180
    status: NodeStatus = NodeStatus.PENDING
    context_version: int = 1
    row_version: int = 1  # 数据库乐观锁版本号
    assigned_agent_id: str | None = None
    critic_score: float | None = None
    blocked_by_hitl: bool = False  # 前端“被上游挂起阻塞”标记
    output_ref: str | None = None
    hitl_reason: str | None = None


class DagSpec(BaseModel):
    root_goal: str
    nodes: list[TaskNode]

    @model_validator(mode="after")
    def check_graph(self) -> "DagSpec":
        ids = [n.node_id for n in self.nodes]
        if len(ids) != len(set(ids)):
            raise ValueError("存在重复的 node_id")
        id_set = set(ids)
        for n in self.nodes:
            if any(d not in id_set for d in n.depends_on):
                raise ValueError(f"节点 {n.node_id} 依赖了不存在的节点")
            if n.node_id in n.depends_on:
                raise ValueError(f"节点 {n.node_id} 自依赖")
        return self
