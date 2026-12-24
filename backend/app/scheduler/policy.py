"""Pluggable assignment policies B1/B2/B3/Ours (§9.1) + L0~L3 degradation rules (§4.5).

Four strategies share the SAME retry/degradation code path; ONLY the agent-selection
rule differs. Baselines B1/B2/B3 are synchronous (no bge-m3 network calls needed);
Ours is scored asynchronously in Allocator so Sem embeddings can be awaited.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Literal

from app.schemas.dag import TaskNode

if TYPE_CHECKING:  # pragma: no cover
    from app.scheduler.allocator import AgentInfo, Allocator, ScoreDetail

PolicyName = Literal["B1", "B2", "B3", "Ours"]
POLICY_NAMES: tuple[str, ...] = ("B1", "B2", "B3", "Ours")
POLICY_LABELS: dict[str, str] = {
    "B1": "轮询分配 Round-Robin",
    "B2": "负载优先 Least-Load",
    "B3": "能力贪婪 Capability-Greedy",
    "Ours": "多维加权动态分配",
}


def find_agent_in_details(
    detail: "ScoreDetail", candidates: list["AgentInfo"]
) -> "AgentInfo":
    for c in candidates:
        if c.agent_id == detail.agent_id:
            return c
    raise KeyError(detail.agent_id)


def select_best_from_details(
    details: list["ScoreDetail"], candidates: list["AgentInfo"]
) -> tuple["AgentInfo", str, list["ScoreDetail"]]:
    ranked = sorted(
        details, key=lambda d: (-d.score, -d.primary_cov, d.agent_id)
    )
    chosen = find_agent_in_details(ranked[0], candidates)
    return chosen, f"auto_score={ranked[0].score:.3f}", ranked


def select_sync_policy(
    policy: str,
    node: TaskNode,
    candidates: list[AgentInfo],
    *,
    allocator: "Allocator",
    rr_index: int = 0,
    rng: random.Random | None = None,
) -> tuple["AgentInfo", str, list["ScoreDetail"]]:
    """Choose one agent for B1/B2/B3 from available online candidates."""
    rng = rng or random.Random(42)
    available = [c for c in candidates if c.online and c.free_slots > 0]
    if not available:
        raise ValueError("候选列表为空或全部实例离线/满载")
    policy = policy.strip()

    if policy == "B1":
        ordered = sorted(available, key=lambda c: c.agent_id)
        chosen = ordered[rr_index % len(ordered)]
        details = [
            allocator.score_agent_sync_components(c, node, include_sem=False)
            for c in ordered
        ]
        return (
            chosen,
            f"round_robin(order_idx={rr_index % len(ordered)}, id={chosen.agent_id})",
            details,
        )

    if policy == "B2":
        details = sorted(
            (
                allocator.score_agent_sync_components(c, node, include_sem=False)
                for c in available
            ),
            key=lambda d: d.agent_id,
        )
        min_ratio = min(c.used_ratio for c in available)
        tied = [c for c in available if abs(c.used_ratio - min_ratio) < 1e-9]
        max_free = max(c.free_slots for c in tied)
        tied = [c for c in tied if c.free_slots == max_free]
        chosen = rng.choice(tied)
        return (
            chosen,
            f"least_load(used_ratio={chosen.used_ratio:.3f}, free_slots={chosen.free_slots}, tied={len(tied)})",
            details,
        )

    if policy == "B3":
        details = [
            allocator.score_agent_sync_components(c, node, include_sem=False)
            for c in available
        ]
        ranked = sorted(
            zip(details, available),
            key=lambda pair: (
                -pair[0].cap,
                -pair[0].load_free,
                -pair[1].free_slots,
                pair[1].agent_id,
            ),
        )
        best_detail, chosen = ranked[0]
        return (
            chosen,
            f"capability_greedy(cap={best_detail.cap:.3f}, free_slots={chosen.free_slots})",
            [pair[0] for pair in ranked],
        )

    raise ValueError(f"非同步策略或未知策略: {policy}（同步支持 B1/B2/B3）")


# ============================================================================
# L0~L3 degradation & retry decision (§4.5 + batch auto_hitl=false rule line 249)
# ============================================================================


class DegradationAction(str, Enum):
    L1_RETRY_INPLACE = "L1_RETRY_INPLACE"
    L1_RETRY_OTHER_INSTANCE = "L1_RETRY_OTHER_INSTANCE"
    L2_CROSS_ROLE_AUX = "L2_CROSS_ROLE_AUX"
    L2_UPGRADE_MODEL = "L2_UPGRADE_MODEL"
    L3_HITL_WAIT = "L3_HITL_WAIT"
    FAIL_AND_SKIP = "FAIL_AND_SKIP"


class FailureKind(str, Enum):
    TEST_FAILED = "TEST_FAILED"
    CRITIC_LOW = "CRITIC_LOW"
    JSON_INVALID = "JSON_INVALID"
    CAPABILITY_GAP = "CAPABILITY_GAP"
    EXEC_TIMEOUT = "EXEC_TIMEOUT"
    UNKNOWN = "UNKNOWN"


@dataclass
class DegradationPlan:
    action: DegradationAction
    reason: str
    next_retry_count: int
    model_tier: str = "main"
    use_thinking: bool = False
    allow_aux_fallback: bool = False
    prefer_other_instance: bool = False
    feed_error_summary: bool = True


def escalate_tier(current: str) -> tuple[str, bool]:
    """main/light -> (pro, False); already pro -> (pro, True 开启思考模式攻坚)."""
    if current in ("light", "main"):
        return "pro", False
    return "pro", True


def decide_degradation(
    node: TaskNode,
    *,
    failure_kind: FailureKind | str,
    auto_hitl: bool = True,
    l2_enabled: bool = True,
    l2_cross_role_enabled: bool = True,
    l2_model_escalation_enabled: bool = True,
    max_retries: int | None = None,
) -> DegradationPlan:
    """Pure decision function for business-level retry vs L2 vs L3 (§4.5).

    - L0 transport retries are handled inside LLMClient tenacity and never consume retry_count.
    - L1 (retry_count == 0): error feedback fed back into prompt, same role (prefer other instance).
    - L2 (retry_count in 1..max-1, or CapabilityGapError): cross-role aux fallback and/or
      model escalation (main -> pro, pro -> thinking enabled). A4 ablation passes l2_enabled=False.
    - L3 (retry_count >= max_retries): auto_hitl=True -> L3_HITL_WAIT; auto_hitl=False -> FAIL_AND_SKIP.
    """
    fk = (
        FailureKind(failure_kind)
        if not isinstance(failure_kind, FailureKind)
        else failure_kind
    )
    limit = node.max_retries if max_retries is None else max_retries
    cur_tier = node.model_tier

    if node.retry_count < limit:
        next_rc = node.retry_count + 1

        # Capability gap -> direct L2
        if fk == FailureKind.CAPABILITY_GAP:
            if l2_enabled and l2_cross_role_enabled:
                return DegradationPlan(
                    action=DegradationAction.L2_CROSS_ROLE_AUX,
                    reason="触发能力缺口 CapabilityGapError，放宽到辅标签候选跨角色派单",
                    next_retry_count=next_rc,
                    model_tier=cur_tier,
                    allow_aux_fallback=True,
                )
            if l2_enabled and l2_model_escalation_enabled:
                next_tier, think = escalate_tier(cur_tier)
                return DegradationPlan(
                    action=DegradationAction.L2_UPGRADE_MODEL,
                    reason="能力缺口且跨角色辅标签未开启，升级模型档位攻坚",
                    next_retry_count=next_rc,
                    model_tier=next_tier,
                    use_thinking=think,
                )

        # First failure retry -> L1
        if node.retry_count == 0:
            prefer_other = fk in (FailureKind.TEST_FAILED, FailureKind.CRITIC_LOW)
            return DegradationPlan(
                action=(
                    DegradationAction.L1_RETRY_OTHER_INSTANCE
                    if prefer_other
                    else DegradationAction.L1_RETRY_INPLACE
                ),
                reason="L1 业务重试：回喂错误摘要，优先同角色其他空闲实例（无则本实例）",
                next_retry_count=next_rc,
                model_tier=cur_tier,
                prefer_other_instance=prefer_other,
            )

        # L1 already failed (retry_count in [1, limit-1]) -> L2
        if l2_enabled and l2_model_escalation_enabled:
            next_tier, think = escalate_tier(cur_tier)
            # 串联策略：进入 L2 第 2 轮重试（retry_count>=2）时同时放宽辅标签跨角色候选
            allow_aux = l2_cross_role_enabled and node.retry_count >= 2
            return DegradationPlan(
                action=DegradationAction.L2_UPGRADE_MODEL,
                reason=(
                    f"L1 第 {node.retry_count} 次重试仍失败，L2 升级模型档位"
                    + ("并开启思考模式" if think else "")
                    + ("，同时放宽辅标签候选" if allow_aux else "")
                ),
                next_retry_count=next_rc,
                model_tier=next_tier,
                use_thinking=think,
                allow_aux_fallback=allow_aux,
            )
        if l2_enabled and l2_cross_role_enabled:
            return DegradationPlan(
                action=DegradationAction.L2_CROSS_ROLE_AUX,
                reason=f"L1 重试失败，L2 放宽辅标签跨角色派单（第 {node.retry_count} 次重试）",
                next_retry_count=next_rc,
                model_tier=cur_tier,
                allow_aux_fallback=True,
            )
        # A4 ablation: L2 disabled -> keep L1 retry until max_retries
        return DegradationPlan(
            action=DegradationAction.L1_RETRY_INPLACE,
            reason="L2 已禁用（如消融 A4），仅执行 L1 原地重试",
            next_retry_count=next_rc,
            model_tier=cur_tier,
        )

    # Reached max_retries -> L3
    if auto_hitl:
        return DegradationPlan(
            action=DegradationAction.L3_HITL_WAIT,
            reason=f"retry_count={node.retry_count} 已达上限 max_retries={limit}，挂起等待人工 resume",
            next_retry_count=node.retry_count,
            model_tier=cur_tier,
        )
    return DegradationPlan(
        action=DegradationAction.FAIL_AND_SKIP,
        reason="auto_hitl=false 批测模式且重试达上限：节点标 FAILED，下游未执行节点标 SKIPPED",
        next_retry_count=node.retry_count,
        model_tier=cur_tier,
    )
