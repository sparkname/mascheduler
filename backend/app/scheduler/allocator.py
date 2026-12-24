"""Multi-dimensional weighted allocator (§4.2) + policy dispatch (§9.1).

    Score(a, n) = w_cap*Cap(a, n) + w_rep*Rep(a) + w_load*LoadFree(a) + w_sem*Sem(a, n)

Component rules (all in [0, 1]):
- capability_ratio (主标签覆盖率, theta_cap criterion):
    |Tags_core(a) ∩ Required(n)| / |Required(n)|
    If Required empty: 1.0 when preferred_role matches (or None) else 0.0.
- Cap:
    primary_cov == 1.0 -> 1.0
    primary_cov >  0   -> primary_cov
    primary_cov == 0 and aux overlap > 0 -> aux_coverage * 0.7 (辅标签兜底折扣)
    Required empty: 1.0 if preferred_role matches (or None) else 0.4
- Rep(a): EWMA reputation (default 0.8), read live from ReputationTracker if attached.
- LoadFree(a) = 1 - OccupiedSlots(a) / MaxSlots(a), read live from Redis ZSET slot keys.
- Sem(a, n): bge-m3 cosine(node.goal_description, agent profile + history-success mean)
  mapped via (cos + 1) / 2, with Redis vector cache inside EmbeddingClient.
"""
from __future__ import annotations

import logging
import random
from dataclasses import dataclass, field
from typing import Any

from app.agents.catalog import (
    ROLE_CATALOG,
    RoleSpec,
    default_agent_specs,
    normalize_role_name,
)
from app.core.config import AppSettings, get_settings
from app.core.exceptions import (
    CapabilityGapError,
    ManualAgentUnavailable,
    NoAvailableAgent,
)
from app.llm.embedding import EmbeddingClient
from app.scheduler.policy import (
    POLICY_NAMES,
    find_agent_in_details,
    select_best_from_details,
    select_sync_policy,
)
from app.scheduler.reputation import ReputationTracker
from app.scheduler.slot_lock import SlotManager
from app.schemas.dag import TaskNode

logger = logging.getLogger(__name__)

AUX_CAP_DISCOUNT = 0.7


@dataclass
class ScoreWeights:
    w_cap: float = 0.40
    w_rep: float = 0.25
    w_load: float = 0.25
    w_sem: float = 0.10

    def with_overrides_and_normalize(
        self, overrides: dict[str, float] | None = None
    ) -> "ScoreWeights":
        vals = {
            "w_cap": self.w_cap,
            "w_rep": self.w_rep,
            "w_load": self.w_load,
            "w_sem": self.w_sem,
        }
        for k, v in (overrides or {}).items():
            if k in vals:
                vals[k] = max(0.0, float(v))
        total = sum(vals.values())
        if total <= 0:
            raise ValueError("权重之和必须大于 0")
        return ScoreWeights(**{k: v / total for k, v in vals.items()})

    def to_dict(self) -> dict[str, float]:
        return {
            "w_cap": self.w_cap,
            "w_rep": self.w_rep,
            "w_load": self.w_load,
            "w_sem": self.w_sem,
        }


@dataclass
class AgentInfo:
    agent_id: str
    role: str
    tags: list[str] = field(default_factory=list)       # 核心标签 Tags(a)
    aux_tags: list[str] = field(default_factory=list)   # 辅标签
    max_slots: int = 2
    used_slots: int = 0
    reputation: float = 0.8
    online: bool = True
    capability_text: str = ""
    success_summaries: list[str] = field(default_factory=list)

    @property
    def free_slots(self) -> int:
        return max(0, self.max_slots - self.used_slots)

    @property
    def used_ratio(self) -> float:
        return self.used_slots / self.max_slots if self.max_slots > 0 else 1.0

    @property
    def load_free(self) -> float:
        return max(0.0, min(1.0, 1.0 - self.used_ratio))

    def semantic_profile_text(self) -> str:
        base = self.capability_text or (
            f"{self.role}，核心能力：{', '.join(self.tags)}；"
            f"辅助能力：{', '.join(self.aux_tags) or '无'}"
        )
        return base


@dataclass
class ScoreDetail:
    agent_id: str
    role: str
    score: float
    cap: float
    rep: float
    load_free: float
    sem: float
    primary_cov: float
    aux_only: bool
    used_slots: int
    max_slots: int
    reputation: float
    weights: dict[str, float] = field(default_factory=dict)

    def short_str(self) -> str:
        return (
            f"{self.agent_id}(S={self.score:.3f}|Cap={self.cap:.2f},Rep={self.rep:.2f},"
            f"LoadFree={self.load_free:.2f},Sem={self.sem:.3f}|主覆盖={self.primary_cov:.2f}"
            f"|槽={self.used_slots}/{self.max_slots})"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "role": self.role,
            "score": round(self.score, 6),
            "cap": round(self.cap, 6),
            "rep": round(self.rep, 6),
            "load_free": round(self.load_free, 6),
            "sem": round(self.sem, 6),
            "primary_cov": round(self.primary_cov, 6),
            "aux_only": self.aux_only,
            "used_slots": self.used_slots,
            "max_slots": self.max_slots,
        }


@dataclass
class AllocationDecision:
    agent: AgentInfo
    reason: str
    policy: str
    scores: list[ScoreDetail]
    allow_aux_fallback: bool = False


def roles_match(agent_role: str, preferred_role: str | None) -> bool:
    if not preferred_role:
        return True
    norm_pref = normalize_role_name(preferred_role)
    norm_agent = normalize_role_name(agent_role)
    return norm_pref == norm_agent or agent_role.lower() == preferred_role.strip().lower()


def capability_ratio(agent: AgentInfo, node: TaskNode) -> float:
    """主标签覆盖率（theta_cap 能力缺口判据，§4.2 末段）。"""
    req = set(node.required_tags)
    if not req:
        return 1.0 if roles_match(agent.role, node.preferred_role) else 0.0
    core = set(agent.tags)
    return len(core & req) / len(req)


def capability_score(agent: AgentInfo, node: TaskNode) -> tuple[float, bool]:
    """Returns (Cap, aux_only_flag) per §4.2 rules."""
    req = set(node.required_tags)
    if not req:
        if roles_match(agent.role, node.preferred_role):
            return 1.0, False
        return 0.4, False
    core = set(agent.tags)
    primary_cov = len(core & req) / len(req)
    if primary_cov >= 1.0:
        return 1.0, False
    if primary_cov > 0.0:
        return primary_cov, False
    # 仅靠辅标签覆盖节点（如 Tester 接手简单 python 编码任务）：覆盖率 × 0.7
    aux = set(agent.aux_tags)
    aux_cov = len(aux & req) / len(req)
    if aux_cov > 0.0:
        return round(aux_cov * AUX_CAP_DISCOUNT, 6), True
    return 0.0, False


def load_free_score(agent: AgentInfo) -> float:
    return agent.load_free


def build_agent_pool(
    reputation_tracker: ReputationTracker | None = None,
) -> list[AgentInfo]:
    """Build default 6 instances (1 Planner, 1 Designer, 2 Coder, 1 Tester, 1 DocReviewer)."""
    pool: list[AgentInfo] = []
    for agent_id, spec in default_agent_specs():
        rep = (
            reputation_tracker.get_reputation(agent_id)
            if reputation_tracker is not None
            else 0.8
        )
        pool.append(
            AgentInfo(
                agent_id=agent_id,
                role=spec.role,
                tags=list(spec.core_tags),
                aux_tags=list(spec.aux_tags),
                max_slots=spec.max_slots,
                used_slots=0,
                reputation=rep,
                online=True,
                capability_text=spec.profile_text(),
            )
        )
    return pool


class Allocator:
    def __init__(
        self,
        *,
        settings: AppSettings | None = None,
        embedding_client: EmbeddingClient | None = None,
        slot_manager: SlotManager | None = None,
        reputation_tracker: ReputationTracker | None = None,
        weights: ScoreWeights | None = None,
        weights_override: dict[str, float] | None = None,
        seed: int = 42,
        theta_cap: float | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.embedding_client = embedding_client
        self.slot_manager = slot_manager
        self.reputation_tracker = reputation_tracker
        base_weights = weights or ScoreWeights(
            w_cap=self.settings.w_cap,
            w_rep=self.settings.w_rep,
            w_load=self.settings.w_load,
            w_sem=self.settings.w_sem,
        )
        self.weights = base_weights.with_overrides_and_normalize(weights_override)
        self.theta_cap = self.theta_cap_override_or_default(theta_cap)
        self.rng = random.Random(seed)
        self._rr_counter = 0
        self._sem_cache: dict[str, float] = {}  # (agent_id, goal_hash) -> sem

    def theta_cap_override_or_default(self, theta_cap: float | None) -> float:
        return self.settings.theta_cap if theta_cap is None else float(theta_cap)

    async def refresh_live_state(self, candidates: list[AgentInfo]) -> None:
        """Refresh used_slots from Redis slot ZSET and reputation from tracker."""
        if self.slot_manager is not None and candidates:
            ids = [c.agent_id for c in candidates]
            used_map = await self.slot_manager.used_slots_many(ids)
            for c in candidates:
                c.used_slots = used_map.get(c.agent_id, 0)
        if self.reputation_tracker is not None:
            for c in candidates:
                c.reputation = self.reputation_tracker.get_reputation(c.agent_id)

    # ------------------------------------------------------------------
    # Scoring
    # ------------------------------------------------------------------
    def score_agent_sync_components(
        self,
        agent: AgentInfo,
        node: TaskNode,
        *,
        include_sem: bool = False,
        sem_value: float | None = None,
        weights: ScoreWeights | None = None,
    ) -> ScoreDetail:
        w = weights or self.weights
        cap, aux_only = capability_score(agent, node)
        primary_cov = capability_ratio(agent, node)
        rep = max(0.0, min(1.0, agent.reputation))
        lf = load_free_score(agent)
        sem = sem_value if sem_value is not None else (0.5 if include_sem else 0.0)
        sem = max(0.0, min(1.0, sem))
        score = w.w_cap * cap + w.w_rep * rep + w.w_load * lf + (w.w_sem * sem if include_sem else w.w_sem * sem)
        return ScoreDetail(
            agent_id=agent.agent_id,
            role=agent.role,
            score=round(score, 6),
            cap=cap,
            rep=round(rep, 6),
            load_free=round(lf, 6),
            sem=round(sem, 6),
            primary_cov=round(primary_cov, 6),
            aux_only=aux_only,
            used_slots=agent.used_slots,
            max_slots=agent.max_slots,
            reputation=round(agent.reputation, 6),
            weights=w.to_dict(),
        )

    async def _agent_semantic_target_vec(
        self, agent: AgentInfo
    ) -> list[float] | None:
        assert self.embedding_client is not None
        profile_vec = await self.embedding_client.embed(agent.semantic_profile_text())
        if not agent.success_summaries:
            return profile_vec
        recent = agent.success_summaries[-10:]
        vecs = [profile_vec]
        for s in recent:
            if s.strip():
                vecs.append(await self.embedding_client.embed(s.strip()))
        dim = len(profile_vec)
        return [sum(v[i] for v in vecs) / len(vecs) for i in range(dim)]

    async def compute_sem(self, agent: AgentInfo, node: TaskNode) -> float:
        if self.embedding_client is None:
            return 0.5
        cache_key = f"{agent.agent_id}::{node.goal_description}::{len(agent.success_summaries)}"
        if cache_key in self._sem_cache:
            return self._sem_cache[cache_key]
        try:
            node_vec = await self.embedding_client.embed(node.goal_description)
            target_vec = await self._agent_semantic_target_vec(agent)
            assert target_vec is not None
            sem = EmbeddingClient.similarity_01(node_vec, target_vec)
            sem = max(0.0, min(1.0, sem))
        except Exception as exc:
            logger.warning(
                "Sem bge-m3 embedding failed for %s, fallback to neutral 0.5: %s",
                agent.agent_id,
                exc,
            )
            sem = 0.5
        self._sem_cache[cache_key] = sem
        return sem

    async def score_candidates_async(
        self, candidates: list[AgentInfo], node: TaskNode
    ) -> list[ScoreDetail]:
        import asyncio

        sems = await asyncio.gather(*(self.compute_sem(c, node) for c in candidates))
        return [
            self.score_agent_sync_components(c, node, include_sem=True, sem_value=sem)
            for c, sem in zip(candidates, sems)
        ]

    # ------------------------------------------------------------------
    # Public entry (§4.2 pseudocode)
    # ------------------------------------------------------------------
    async def pick_agent(
        self,
        node: TaskNode,
        candidates: list[AgentInfo],
        *,
        policy: str = "Ours",
        allow_aux_fallback: bool = False,
        respect_theta: bool | None = None,
        weights_override: dict[str, float] | None = None,
        exclude_agent_ids: set[str] | None = None,
    ) -> AllocationDecision:
        policy = policy.strip()
        if policy not in POLICY_NAMES:
            raise ValueError(f"未知策略 {policy}，支持 {POLICY_NAMES}")

        await self.refresh_live_state(candidates)

        # 1) Manual assignment has absolute top priority (§4.2 pseudocode)
        if node.manual_agent_id:
            target = next(
                (c for c in candidates if c.agent_id == node.manual_agent_id), None
            )
            if target is not None and target.online and target.free_slots > 0:
                detail = self.score_agent_sync_components(target, node)
                logger.info(
                    "Manual assignment node=%s -> %s (free_slots=%s)",
                    node.node_id,
                    target.agent_id,
                    target.free_slots,
                )
                return AllocationDecision(
                    agent=target,
                    reason="manual",
                    policy=policy,
                    scores=[detail],
                    allow_aux_fallback=allow_aux_fallback,
                )
            raise ManualAgentUnavailable(
                f"手动指定的实例 {node.manual_agent_id} 不存在、离线或槽位已满"
            )

        exclude = exclude_agent_ids or set()
        pool = [c for c in candidates if c.agent_id not in exclude]

        if policy == "Ours":
            available = [c for c in pool if c.online and c.free_slots > 0]
            if not available:
                raise NoAvailableAgent("全部候选实例满载或离线")
            active_weights = (
                self.weights.with_overrides_and_normalize(weights_override)
                if weights_override is not None
                else self.weights
            )
            details = await self.score_candidates_async(available, node)
            for d in details:
                d.weights = active_weights.to_dict()
                d.score = round(
                    active_weights.w_cap * d.cap
                    + active_weights.w_rep * d.rep
                    + active_weights.w_load * d.load_free
                    + active_weights.w_sem * d.sem,
                    6,
                )
            chosen, reason, ranked = select_best_from_details(details, available)
            chosen_detail = ranked[0]

            do_theta = (
                (not allow_aux_fallback) if respect_theta is None else respect_theta
            )
            if do_theta and chosen_detail.primary_cov < self.theta_cap:
                msg = (
                    f"最高能力覆盖率 {chosen_detail.primary_cov:.2f} "
                    f"低于阈值 {self.theta_cap} (best={chosen.agent_id})"
                )
                logger.warning("CapabilityGapError on node=%s: %s", node.node_id, msg)
                raise CapabilityGapError(msg)

            self._log_breakdown(node, policy, chosen, reason, ranked)
            return AllocationDecision(
                agent=chosen,
                reason=reason,
                policy=policy,
                scores=ranked,
                allow_aux_fallback=allow_aux_fallback,
            )

        # B1 / B2 / B3 synchronous policies
        try:
            chosen, reason, details = select_sync_policy(
                policy,
                node,
                pool,
                allocator=self,
                rr_index=self._rr_counter,
                rng=self.rng,
            )
        except ValueError as exc:
            raise NoAvailableAgent(str(exc)) from exc

        if policy == "B1":
            self._rr_counter += 1
        self._log_breakdown(node, policy, chosen, reason, details)
        return AllocationDecision(
            agent=chosen,
            reason=reason,
            policy=policy,
            scores=details,
            allow_aux_fallback=allow_aux_fallback,
        )

    def reset_round_robin(self) -> None:
        self._rr_counter = 0

    @staticmethod
    def _log_breakdown(
        node: TaskNode,
        policy: str,
        chosen: AgentInfo,
        reason: str,
        details: list[ScoreDetail],
    ) -> None:
        top = ", ".join(d.short_str() for d in details[:5])
        logger.info(
            "Allocator[%s] node=%s chosen=%s (%s) | candidates: %s",
            policy,
            node.node_id,
            chosen.agent_id,
            reason,
            top,
        )
