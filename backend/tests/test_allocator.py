"""Tests for multi-dimensional allocator, Cap/aux rules, policies and theta_cap."""
from __future__ import annotations

import logging

import pytest

from app.core.exceptions import (
    CapabilityGapError,
    ManualAgentUnavailable,
    NoAvailableAgent,
)
from app.scheduler.allocator import (
    AgentInfo,
    Allocator,
    ScoreWeights,
    build_agent_pool,
    capability_ratio,
    capability_score,
)
from app.schemas.dag import TaskNode


def make_coder(agent_id: str, *, used: int = 0, max_slots: int = 2, rep: float = 0.8, online: bool = True) -> AgentInfo:
    return AgentInfo(
        agent_id=agent_id,
        role="CoderAgent",
        tags=["python", "coding", "algorithm"],
        aux_tags=["debug", "testing"],
        max_slots=max_slots,
        used_slots=used,
        reputation=rep,
        online=online,
    )


def make_node(**kw) -> TaskNode:
    base = dict(
        node_id="n_code",
        title="实现限流模块",
        goal_description="用 Python 实现线程安全的滑动窗口限流器",
        required_tags=["python", "coding"],
    )
    base.update(kw)
    return TaskNode(**base)


def test_cap_primary_partial_aux_discount_and_empty_required():
    coder = make_coder("CoderAgent-1")
    tester = AgentInfo(
        agent_id="TesterAgent-1",
        role="TesterAgent",
        tags=["testing", "debug", "edge-case"],
        aux_tags=["python", "coding"],
    )

    n_full = make_node(required_tags=["python", "coding"])
    assert capability_score(coder, n_full) == (1.0, False)
    assert capability_ratio(coder, n_full) == 1.0

    # Partial primary coverage: python matched, architecture not in coder core -> 0.5
    n_part = make_node(required_tags=["python", "architecture"])
    cap_part, aux_part = capability_score(coder, n_part)
    assert cap_part == 0.5 and aux_part is False

    # Tester has ZERO primary overlap on coding node, aux covers python & coding -> (2/2)*0.7 = 0.7
    n_code3 = make_node(required_tags=["python", "coding", "algorithm"])
    assert capability_ratio(tester, n_code3) == 0.0  # theta_cap uses primary ratio only
    cap_aux, aux_only = capability_score(tester, n_code3)
    assert aux_only is True
    assert cap_aux == pytest.approx(2 / 3 * 0.7, abs=1e-4)

    # Required empty: preferred_role match -> 1.0; mismatch -> 0.4 Cap and 0.0 primary ratio
    n_empty_match = make_node(required_tags=[], preferred_role="CoderAgent")
    assert capability_score(coder, n_empty_match) == (1.0, False)
    n_empty_other = make_node(required_tags=[], preferred_role="TesterAgent")
    assert capability_score(coder, n_empty_other) == (0.4, False)
    assert capability_ratio(coder, n_empty_other) == 0.0
    assert capability_score(tester, n_empty_other)[0] == 1.0


@pytest.mark.asyncio
async def test_dod_ours_picks_idle_high_rep_over_loaded_low_rep_while_b1_rr_and_b2_load():
    """Step 2 DoD core scenario:
    Two same-role instances:
      - CoderAgent-1: high load (1/2 occupied -> LoadFree=0.5) and low reputation (0.4)
      - CoderAgent-2: completely free (0/2) and high reputation (0.95)
    Ours must pick CoderAgent-2; B1 round-robins A/B/A; B2 only looks at slots.
    """
    node = make_node()
    allocator = Allocator(seed=7)
    a = make_coder("CoderAgent-1", used=1, rep=0.4)
    b = make_coder("CoderAgent-2", used=0, rep=0.95)

    d_ours = await allocator.pick_agent(node, [a, b], policy="Ours")
    assert d_ours.agent.agent_id == "CoderAgent-2"
    assert d_ours.reason.startswith("auto_score=")
    # Cap equal -> difference comes from Rep and LoadFree
    top = d_ours.scores[0]
    assert top.agent_id == "CoderAgent-2"
    assert top.cap == 1.0 and top.load_free == 1.0 and top.rep == 0.95

    # B1 round-robin ignores reputation/load: alternates by sorted agent_id
    allocator.reset_round_robin()
    seq = []
    for _ in range(4):
        # keep both with free slots so both remain candidates
        a.used_slots = 1
        b.used_slots = 0
        dec = await allocator.pick_agent(node, [a, b], policy="B1")
        seq.append(dec.agent.agent_id)
    assert seq == ["CoderAgent-1", "CoderAgent-2", "CoderAgent-1", "CoderAgent-2"]

    # B2 least-load: picks whichever has more free slots even if its reputation is terrible
    b.reputation = 0.1
    b.used_slots = 1
    a.used_slots = 1
    # equal occupancy -> still picks from tied set; now make B busier (1/2 vs A 0/2)
    a.used_slots = 0
    b.used_slots = 1
    a.reputation = 0.99
    b.reputation = 0.05
    d_b2 = await allocator.pick_agent(node, [b, a], policy="B2")
    assert d_b2.agent.agent_id == "CoderAgent-1"  # because A has 0/2 used (more free), NOT because of rep

    # Prove B2 ignores reputation: reverse reputations AND loads
    a.used_slots = 1
    b.used_slots = 0
    a.reputation = 0.99
    b.reputation = 0.05
    d_b2_rev = await allocator.pick_agent(node, [a, b], policy="B2")
    assert d_b2_rev.agent.agent_id == "CoderAgent-2"  # still B despite B's awful rep


@pytest.mark.asyncio
async def test_b3_capability_greedy_ignores_reputation_and_load():
    # Coder with Cap=1.0 but full load 1/2 and terrible rep 0.1
    c_busy_bad = make_coder("CoderAgent-1", used=1, rep=0.1)
    # Tester aux-only Cap = (2/2)*0.7 = 0.7 but idle and high rep
    tester = AgentInfo(
        agent_id="TesterAgent-1",
        role="TesterAgent",
        tags=["testing", "debug", "edge-case"],
        aux_tags=["python", "coding"],
        max_slots=2,
        used_slots=0,
        reputation=0.99,
    )
    node = make_node(required_tags=["python", "coding"])
    allocator = Allocator(seed=1)
    dec = await allocator.pick_agent(node, [tester, c_busy_bad], policy="B3")
    assert dec.agent.agent_id == "CoderAgent-1"
    assert dec.scores[0].cap == 1.0


@pytest.mark.asyncio
async def test_theta_cap_capability_gap_and_l2_aux_fallback():
    # Only Tester + Planner available for a pure coding task -> primary coverage = 0 < theta_cap 0.6
    tester = AgentInfo(
        agent_id="TesterAgent-1",
        role="TesterAgent",
        tags=["testing", "debug", "edge-case"],
        aux_tags=["python", "coding"],
        max_slots=2,
        reputation=0.9,
    )
    node = make_node(required_tags=["python", "coding"])
    allocator = Allocator(theta_cap=0.6)

    with pytest.raises(CapabilityGapError, match="低于阈值"):
        await allocator.pick_agent(node, [tester], policy="Ours")

    # L2 跨角色放宽后允许选中辅标签候选
    dec = await allocator.pick_agent(
        node, [tester], policy="Ours", allow_aux_fallback=True
    )
    assert dec.agent.agent_id == "TesterAgent-1"
    assert dec.scores[0].aux_only is True

    # Baseline B1/B2/B3 不做 theta 拦截
    dec_b1 = await allocator.pick_agent(node, [tester], policy="B1")
    assert dec_b1.agent.agent_id == "TesterAgent-1"


@pytest.mark.asyncio
async def test_manual_override_offline_full_and_no_available_agent():
    allocator = Allocator()
    a = make_coder("CoderAgent-1", used=0, rep=0.1)
    b = make_coder("CoderAgent-2", used=0, rep=0.99)
    n_manual = make_node(manual_agent_id="CoderAgent-1")
    dec = await allocator.pick_agent(n_manual, [a, b], policy="Ours")
    assert dec.agent.agent_id == "CoderAgent-1" and dec.reason == "manual"

    # Manual target full -> ManualAgentUnavailable
    a_full = make_coder("CoderAgent-1", used=2, max_slots=2)
    with pytest.raises(ManualAgentUnavailable):
        await allocator.pick_agent(n_manual, [a_full, b], policy="Ours")

    # All candidates full or offline -> NoAvailableAgent
    off = make_coder("CoderAgent-3", online=False)
    with pytest.raises(NoAvailableAgent):
        await allocator.pick_agent(make_node(), [a_full, off], policy="Ours")


@pytest.mark.asyncio
async def test_weights_override_normalizes_for_ablation(caplog):
    allocator = Allocator()
    # A1 Ours w/o Load: w_load=0, remaining normalized to sum=1
    w = allocator.weights.with_overrides_and_normalize({"w_load": 0.0})
    assert w.w_load == 0.0
    assert w.w_cap + w.w_rep + w.w_sem == pytest.approx(1.0)

    # A3 Ours w/o Cap
    w2 = allocator.weights.with_overrides_and_normalize({"w_cap": 0.0})
    assert w2.w_cap == 0.0 and w2.w_rep > 0.2

    node = make_node()
    c1 = make_coder("CoderAgent-1", used=0, rep=0.8)
    with caplog.at_level(logging.INFO):
        await allocator.pick_agent(node, [c1], policy="Ours")
    joined = " ".join(caplog.messages)
    assert "Allocator[Ours]" in joined and "Cap=" in joined and "Sem=" in joined


def test_default_pool_has_six_instances():
    pool = build_agent_pool()
    assert len(pool) == 6
    roles = {p.role for p in pool}
    assert len(roles) == 5
    coders = [p for p in pool if p.role == "CoderAgent"]
    assert sorted(c.agent_id for c in coders) == ["CoderAgent-1", "CoderAgent-2"]
