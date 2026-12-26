"""BaseAgent unified execution template (§6.2).

Every role inherits BaseAgent; subclasses only customize build_prompt(), parse_result()
and (for Tester/DocReviewer) post_process(). Cross-cutting concerns are centralized here:
- ResultCache lookup (only skips LLM, never slot/state transitions)
- LLM call with explicit model tier + thinking switch + timeout + token/cost accounting
- Artifact persistence under workspace/{task_id}/{node_id}/
- MessageEnvelope (§3.2) packaging and execution_logs persistence (without double-counting tokens)
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.artifacts import ArtifactStore, format_upstream_context
from app.core.config import AppSettings, get_settings
from app.core.exceptions import ConfigurationError, SandboxUnavailableError
from app.db.crud import save_execution_log
from app.llm import json_repair
from app.llm.deepseek_client import LLMClient, LLMResult
from app.sandbox import SandboxRunner
from app.scheduler.cache import ResultCache
from app.scheduler.policy import FailureKind
from app.schemas.dag import TaskNode
from app.schemas.envelope import MessageEnvelope, TokenUsage
from redis.asyncio import Redis

logger = logging.getLogger(__name__)


@dataclass
class AgentServices:
    llm: LLMClient
    artifacts: ArtifactStore
    cache: ResultCache | None = None
    sandbox: SandboxRunner | None = None
    session_factory: async_sessionmaker[AsyncSession] | None = None
    redis: Redis | None = None
    settings: AppSettings = field(default_factory=get_settings)


@dataclass
class AgentResult:
    passed: bool = True
    summary: str = ""
    files: dict[str, str] = field(default_factory=dict)
    verdict: dict[str, Any] | None = None
    critic_score: float | None = None
    failure_kind: str | None = None
    error_brief: str = ""
    token_usage: TokenUsage = field(default_factory=TokenUsage)
    cost_yuan: float = 0.0
    model: str = ""
    latency_ms: int = 0
    cache_hit: bool = False
    artifact_dir: str = ""
    raw_content: str = ""
    envelope: MessageEnvelope | None = None

    def output_payload(self) -> dict[str, Any]:
        return {
            "summary": self.summary,
            "files": self.files,
            "verdict": self.verdict,
            "critic_score": self.critic_score,
            "passed": self.passed,
            "artifact_dir": self.artifact_dir,
            "error_brief": self.error_brief,
        }

    def to_cache_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "summary": self.summary,
            "files": self.files,
            "verdict": self.verdict,
            "critic_score": self.critic_score,
            "failure_kind": self.failure_kind,
            "error_brief": self.error_brief,
        }


class BaseAgent:
    __test__ = False  # prevent pytest from collecting role classes as test classes
    role_name: str = "BaseAgent"
    tags: list[str] = []
    aux_tags: list[str] = []
    msg_type: str = "RESP"
    use_json_mode: bool = True

    def __init__(self, agent_id: str) -> None:
        self.agent_id = agent_id

    # ------------------------------------------------------------------
    # Hooks implemented by subclasses
    # ------------------------------------------------------------------
    def build_prompt(
        self,
        node: TaskNode,
        upstream_outputs: dict[str, dict[str, Any]],
        *,
        feedback: str = "",
    ) -> list[dict[str, Any]]:
        raise NotImplementedError

    def parse_result(self, raw: str, node: TaskNode) -> dict[str, Any]:
        raise NotImplementedError

    async def post_process(
        self,
        node: TaskNode,
        upstream_outputs: dict[str, dict[str, Any]],
        parsed: dict[str, Any],
        services: AgentServices,
        *,
        fault_mode: str | None = None,
        test_case: str | None = None,
    ) -> dict[str, Any]:
        return parsed

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------
    def _context_block(self, node: TaskNode, upstream_outputs: dict[str, dict[str, Any]], feedback: str) -> str:
        root_ctx = upstream_outputs.get("__root__", {})
        root_text = root_ctx.get("summary") if isinstance(root_ctx, dict) else ""
        parts = [
            f"节点ID：{node.node_id}｜标题：{node.title}",
            f"节点目标：{node.goal_description}",
        ]
        if root_text:
            parts.append(f"根需求背景：{root_text}")
        parts.append(f"补充约束：{node.extra_constraints or '无'}")
        if node.manual_agent_id:
            parts.append(f"人工指定执行实例：{node.manual_agent_id}")
        parts.append(format_upstream_context(upstream_outputs))
        if feedback:
            parts.append(f"【上一轮失败反馈 / 必须修复的问题】\n{feedback[:4000]}")
        return "\n\n".join(parts)

    @staticmethod
    def _parse_json_obj(raw: str) -> dict[str, Any]:
        data = json_repair.loads(raw)
        if not isinstance(data, dict):
            raise ValueError(f"期望 JSON 对象，实际为 {type(data).__name__}")
        return data

    @staticmethod
    def _normalize_files(parsed: dict[str, Any], default_name: str = "solution.py") -> dict[str, str]:
        files: dict[str, str] = {}
        raw_files = parsed.get("files")
        if isinstance(raw_files, dict):
            for k, v in raw_files.items():
                files[str(k)] = str(v)
        elif isinstance(raw_files, list):
            for item in raw_files:
                if isinstance(item, dict) and item.get("path"):
                    files[str(item["path"])] = str(item.get("content", ""))
        if not files and isinstance(parsed.get("code"), str) and parsed["code"].strip():
            files[default_name] = parsed["code"]
        return files

    # ------------------------------------------------------------------
    # Template method
    # ------------------------------------------------------------------
    async def execute(
        self,
        node: TaskNode,
        upstream_outputs: dict[str, dict[str, Any]],
        services: AgentServices,
        *,
        model_tier: str | None = None,
        thinking_enabled: bool = False,
        feedback: str = "",
        fault_mode: str | None = None,
        test_case: str | None = None,
    ) -> AgentResult:
        t0 = time.perf_counter()
        tier = model_tier or node.model_tier or "main"
        model = services.llm.model_for(tier)
        messages = self.build_prompt(node, upstream_outputs, feedback=feedback)

        cache_key: str | None = None
        cached: Any = None
        if services.cache is not None and services.cache.enabled:
            cache_key = services.cache.build_node_key(
                node,
                messages,
                model=model,
                thinking_enabled=thinking_enabled,
                upstream_texts={
                    k: json.dumps(v, ensure_ascii=False, sort_keys=True)
                    for k, v in upstream_outputs.items()
                    if k != "__root__"
                },
            )
            cached = await services.cache.get(cache_key)

        token_usage = TokenUsage()
        cost_yuan = 0.0
        raw_content = ""
        cache_hit = False

        if isinstance(cached, dict):
            cache_hit = True
            parsed = cached
            result = AgentResult(
                passed=bool(cached.get("passed", True)),
                summary=str(cached.get("summary", "")),
                files=dict(cached.get("files") or {}),
                verdict=cached.get("verdict"),
                critic_score=cached.get("critic_score"),
                failure_kind=cached.get("failure_kind"),
                error_brief=str(cached.get("error_brief") or ""),
                cache_hit=True,
                model=model,
            )
        else:
            llm_res: LLMResult | None = None
            try:
                llm_res = await asyncio.wait_for(
                    services.llm.chat(
                        messages,
                        model=model,
                        model_tier=tier,
                        thinking_enabled=thinking_enabled,
                        response_format={"type": "json_object"} if self.use_json_mode else None,
                        timeout_sec=float(min(max(node.timeout_sec, 20), 120)),
                        log_context={
                            "job_id": node_job_id(node),
                            "node_id": node.node_id,
                            "attempt_no": node.retry_count + 1,
                            "agent_id": self.agent_id,
                            "action": "LLM_CALL",
                        },
                    ),
                    timeout=float(node.timeout_sec + 15),
                )
                token_usage = llm_res.token_usage
                cost_yuan = llm_res.cost_yuan
                raw_content = llm_res.content
                parsed = self.parse_result(raw_content, node)
                parsed = await self.post_process(
                    node,
                    upstream_outputs,
                    parsed,
                    services,
                    fault_mode=fault_mode,
                    test_case=test_case,
                )
                result = AgentResult(
                    passed=bool(parsed.get("passed", True)),
                    summary=str(parsed.get("summary") or ""),
                    files=dict(parsed.get("files") or {}),
                    verdict=parsed.get("verdict"),
                    critic_score=parsed.get("critic_score"),
                    failure_kind=parsed.get("failure_kind"),
                    error_brief=str(parsed.get("error_brief") or ""),
                    token_usage=token_usage,
                    cost_yuan=cost_yuan,
                    model=llm_res.model,
                    raw_content=raw_content,
                )
                if result.passed and cache_key is not None and services.cache is not None:
                    await services.cache.set(cache_key, result.to_cache_dict())
            except asyncio.TimeoutError:
                result = AgentResult(
                    passed=False,
                    summary="执行超时",
                    failure_kind=FailureKind.EXEC_TIMEOUT.value,
                    error_brief=f"节点在 {node.timeout_sec}s 内未完成执行（超时强杀）",
                    token_usage=token_usage,
                    cost_yuan=cost_yuan,
                    model=model,
                    raw_content=raw_content,
                )
            except json_repair.JSONRepairError as exc:
                result = AgentResult(
                    passed=False,
                    summary="模型输出 JSON 解析失败",
                    failure_kind=FailureKind.JSON_INVALID.value,
                    error_brief=f"JSON 解析/校验失败: {str(exc)[:1200]}",
                    token_usage=token_usage,
                    cost_yuan=cost_yuan,
                    model=model,
                    raw_content=raw_content,
                )
            except ValueError as exc:
                result = AgentResult(
                    passed=False,
                    summary="产物格式或语法校验失败",
                    failure_kind=FailureKind.JSON_INVALID.value,
                    error_brief=f"产物校验失败: {str(exc)[:1200]}",
                    token_usage=token_usage,
                    cost_yuan=cost_yuan,
                    model=model,
                    raw_content=raw_content,
                )
            except (ConfigurationError, SandboxUnavailableError):
                raise
            except Exception as exc:
                # L0 transport retries were already attempted inside LLMClient tenacity
                result = AgentResult(
                    passed=False,
                    summary="调用或执行异常",
                    failure_kind=FailureKind.UNKNOWN.value,
                    error_brief=f"{type(exc).__name__}: {str(exc)[:1200]}",
                    token_usage=token_usage,
                    cost_yuan=cost_yuan,
                    model=model,
                    raw_content=raw_content,
                )

        result.latency_ms = int((time.perf_counter() - t0) * 1000)
        task_id = node_job_id(node)
        job_id_clean = task_id if task_id != "default_job" else ""

        # Package standard MessageEnvelope (§3.2)
        env_type = self.msg_type if result.passed else "ERROR"
        env = MessageEnvelope(
            trace_id=f"trace_{job_id_clean or task_id}",
            task_id=job_id_clean or task_id,
            node_id=node.node_id,
            from_agent=self.agent_id,
            to_agent="SchedulerEngine",
            msg_type=env_type,  # type: ignore[arg-type]
            payload={
                "summary": result.summary,
                "artifact_dir": "",
                "files": sorted(result.files.keys()),
                "verdict": result.verdict,
                "cache_hit": cache_hit,
                "model": result.model,
                "error_brief": result.error_brief if not result.passed else "",
            },
            token_usage=result.token_usage,
            latency_ms=result.latency_ms,
        )
        result.envelope = env

        # Persist artifact directory first so artifact_dir is filled into output_json
        result.artifact_dir = services.artifacts.save(
            task_id=job_id_clean or task_id,
            node_id=node.node_id,
            summary=result.summary,
            files=result.files,
            verdict=result.verdict,
            output_json=result.output_payload(),
            envelope=env,
        )
        env.payload["artifact_dir"] = result.artifact_dir

        # Persist envelope to execution_logs with zero extra tokens (LLMClient already logged usage)
        if services.session_factory is not None:
            try:
                async with services.session_factory() as db:
                    await save_execution_log(
                        db,
                        job_id=job_id_clean or None,
                        node_id=node.node_id,
                        attempt_no=node.retry_count + 1,
                        agent_id=self.agent_id,
                        action="AGENT_RUN",
                        prompt_text=json.dumps(messages, ensure_ascii=False)[:8000],
                        response_text=result.summary[:4000],
                        verdict_json={
                            **(result.verdict or {}),
                            "passed": result.passed,
                            "cache_hit": cache_hit,
                            "failure_kind": result.failure_kind,
                            "error_brief": result.error_brief,
                        },
                        usage=TokenUsage(),
                        cost_yuan=0.0,
                        latency_ms=result.latency_ms,
                        envelope=env.model_dump(),
                    )
            except Exception as exc:
                logger.warning("Failed to persist AGENT_RUN envelope log: %s", exc)

        return result


_JOB_ID_CTX: dict[int, str] = {}


def attach_job_id(node: TaskNode, job_id: str) -> TaskNode:
    """Bind transient job_id onto node instance (Pydantic private attr) for artifact/log paths."""
    object.__setattr__(node, "_job_id", job_id)
    return node


def node_job_id(node: TaskNode) -> str:
    return str(getattr(node, "_job_id", None) or "default_job")
