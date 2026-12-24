"""Planner decomposition pipeline (§4.1).

Pipeline:
1. Prompt: user requirement + 5-role tag table + node JSON schema -> main LLM (JSON mode,
   thinking disabled, temperature=0.2).
2. Parse json_repair -> DagSpec.model_validate (field types, unique IDs, dep existence)
   plus node count bounds [min_nodes, max_nodes].
3. Kahn topological sort & cycle detection (topology.analyze_dag).
4. On JSON/Validation/cycle failure: feed back Pydantic error text or cycle nodes+edges
   for targeted correction, up to `max_repairs` (default 2). Raise
   PlannerDecompositionError if still failing.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from app.agents.catalog import ALL_CORE_TAGS, ROLE_CATALOG, normalize_role_name
from app.core.config import AppSettings, get_settings
from app.core.exceptions import CycleDetectedError, PlannerDecompositionError
from app.llm import json_repair
from app.llm.deepseek_client import LLMClient
from app.schemas.dag import DagSpec
from app.schemas.envelope import TokenUsage
from app.scheduler.topology import TopoResult, analyze_dag

logger = logging.getLogger(__name__)


def role_table_markdown() -> str:
    rows = [
        "| 角色 role | 核心能力标签（核心标签请优先从这里取） | 辅助标签 | 职责说明 |",
        "|---|---|---|---|",
    ]
    for spec in ROLE_CATALOG.values():
        rows.append(
            f"| {spec.role} | {', '.join(spec.core_tags)} | "
            f"{', '.join(spec.aux_tags) or '-'} | {spec.summary} |"
        )
    return "\n".join(rows)


def planner_system_prompt() -> str:
    schema_example = {
        "root_goal": "用户原始需求的一句话概括",
        "nodes": [
            {
                "node_id": "node_design",
                "title": "接口与数据库设计",
                "goal_description": "设计核心数据模型、REST API 路径与请求响应字段，输出 SQL DDL",
                "required_tags": ["api", "database"],
                "aux_tags": ["architecture"],
                "preferred_role": "DesignerAgent",
                "depends_on": [],
                "extra_constraints": "字段命名采用 snake_case，兼容 Python 3.11",
                "model_tier": "main",
                "max_retries": 3,
                "timeout_sec": 180,
            }
        ],
    }
    return f"""你是 PlannerAgent（软件研发规划师），负责把用户的软件需求拆解成一个无环有向图（DAG）的子任务集合。

## 可用角色池与能力标签表
{role_table_markdown()}

## 严格规则
1. 子任务数量控制在 4～16 个（需求简单时可取 4～5 个，复杂多服务需求最多 16 个）。
2. 每个节点必须包含：node_id（英文蛇形命名、全局唯一、简短有语义）、title、goal_description（自包含的具体目标与交付物说明）、required_tags（字符串列表，主能力标签，优先取自核心标签池 {ALL_CORE_TAGS}）、preferred_role（必须精确等于上表 5 个角色名之一，如 CoderAgent）、depends_on（上游 node_id 字符串列表，无依赖给空列表 []）。
3. 可选字段：aux_tags（辅标签列表）、extra_constraints、model_tier（"main" 或 "pro" 或 "light"，默认 "main"）、max_retries（默认 3）、timeout_sec（默认 180）。
4. 依赖关系严禁成环：不允许 A 依赖 B 同时 B 依赖 A。所有 depends_on 必须引用已声明的 node_id。
5. 典型研发流向：规划/需求分析 -> 架构与接口/数据库设计 -> 编码实现 -> 测试验证 -> 审查与文档汇总。不同模块的编码节点可以并行（依赖同一个设计节点），测试/审查节点依赖对应编码节点。
6. 只输出合法 JSON 对象（格式为 {{"root_goal": ..., "nodes": [...]}}），不要输出 Markdown 代码块或任何解释文字。

## JSON 示例结构
{json.dumps(schema_example, ensure_ascii=False, indent=2)}
"""


@dataclass
class PlannerResult:
    dag: DagSpec
    topo: TopoResult
    attempts: int = 1
    repair_count: int = 0
    token_usage: TokenUsage = field(default_factory=TokenUsage)
    cost_yuan: float = 0.0
    model: str = ""
    raw_outputs: list[str] = field(default_factory=list)


def _normalize_dag_payload(data: Any) -> Any:
    """Normalize preferred_role aliases (e.g. 'Coder' -> 'CoderAgent') before validation."""
    if not isinstance(data, dict):
        return data
    out = dict(data)
    nodes = out.get("nodes")
    if isinstance(nodes, list):
        new_nodes = []
        for nd in nodes:
            if isinstance(nd, dict):
                nd2 = dict(nd)
                if nd2.get("preferred_role"):
                    nd2["preferred_role"] = normalize_role_name(nd2["preferred_role"])
                new_nodes.append(nd2)
            else:
                new_nodes.append(nd)
        out["nodes"] = new_nodes
    return out


class Planner:
    def __init__(
        self,
        llm: LLMClient,
        *,
        settings: AppSettings | None = None,
        max_repairs: int = 2,
        min_nodes: int = 4,
        max_nodes: int = 16,
    ) -> None:
        self.llm = llm
        self.settings = settings or llm.settings or get_settings()
        self.max_repairs = max_repairs
        self.min_nodes = min_nodes
        self.max_nodes = max_nodes

    async def decompose(
        self,
        requirement: str,
        *,
        job_id: str | None = None,
        root_goal_hint: str | None = None,
    ) -> PlannerResult:
        system_prompt = planner_system_prompt()
        user_prompt = f"用户需求：\n{requirement.strip()}\n\n请拆解为符合要求的 DAG JSON。"
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        agg_usage = TokenUsage()
        agg_cost = 0.0
        raw_outputs: list[str] = []
        last_error = ""

        for attempt in range(self.max_repairs + 1):
            res = await self.llm.chat(
                messages,
                model_tier="main",
                thinking_enabled=False,
                response_format={"type": "json_object"},
                log_context={
                    "job_id": job_id,
                    "node_id": "planner_decompose",
                    "action": "PLANNER_DECOMPOSE",
                },
            )
            raw_outputs.append(res.content)
            agg_usage.prompt_tokens += res.token_usage.prompt_tokens
            agg_usage.completion_tokens += res.token_usage.completion_tokens
            agg_usage.cached_tokens += res.token_usage.cached_tokens
            agg_usage.total_tokens += res.token_usage.total_tokens
            agg_cost += res.cost_yuan

            error_feedback: str | None = None
            try:
                parsed = _normalize_dag_payload(json_repair.loads(res.content))
                if not isinstance(parsed, dict):
                    raise ValueError("顶层 JSON 必须是对象（含 root_goal 与 nodes 字段）")
                if root_goal_hint and not parsed.get("root_goal"):
                    parsed["root_goal"] = root_goal_hint
                spec = DagSpec.model_validate(parsed)
                n_nodes = len(spec.nodes)
                if n_nodes < self.min_nodes or n_nodes > self.max_nodes:
                    raise ValueError(
                        f"节点数量 {n_nodes} 不在要求区间 [{self.min_nodes}, {self.max_nodes}] 内"
                    )
                topo = analyze_dag(spec)
                return PlannerResult(
                    dag=spec,
                    topo=topo,
                    attempts=attempt + 1,
                    repair_count=attempt,
                    token_usage=agg_usage,
                    cost_yuan=round(agg_cost, 8),
                    model=res.model,
                    raw_outputs=raw_outputs,
                )
            except CycleDetectedError as exc:
                error_feedback = (
                    f"拓扑排序发现环路（Kahn 算法未弹出节点数大于 0）：\n"
                    f"- 未弹出的节点列表：{exc.remaining_nodes}\n"
                    f"- 这些节点之间疑似成环的依赖边（上游 -> 下游）：{exc.cycle_edges}\n"
                    f"请检查上述节点的 depends_on，删掉或调整造成闭环的依赖方向，"
                    f"保证形成单向流动的无环图，并重新输出完整 JSON。"
                )
            except Exception as exc:
                err_name = type(exc).__name__
                error_feedback = (
                    f"输出未通过 JSON 解析或 DagSpec 强类型校验（{err_name}）：\n"
                    f"{str(exc)[:1800]}\n"
                    f"请针对上述错误定点修正（确保 node_id 唯一、depends_on 只引用存在的节点、"
                    f"preferred_role 为 5 个标准角色名之一、字段类型正确、节点数在 "
                    f"[{self.min_nodes}, {self.max_nodes}] 内），重新输出完整合法 JSON。"
                )

            last_error = error_feedback or "未知错误"
            logger.warning("Planner attempt %s failed: %s", attempt + 1, last_error[:300])
            if attempt < self.max_repairs:
                messages = messages + [
                    {"role": "assistant", "content": res.content},
                    {"role": "user", "content": error_feedback},
                ]

        raise PlannerDecompositionError(
            f"Planner 拆解在 {self.max_repairs} 次自修复后仍失败：{last_error[:600]}"
        )
