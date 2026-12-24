"""Tests for ResultCache (§4.4), ReputationTracker EWMA (§4.2), and degradation policy (§4.5)."""
from __future__ import annotations

import pytest
import redis.asyncio as aioredis
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.db.models import AgentReputationRow
from app.db.session import create_engine, create_session_factory
from app.scheduler.cache import ResultCache, compute_upstream_fingerprints
from app.scheduler.policy import (
    DegradationAction,
    FailureKind,
    decide_degradation,
)
from app.scheduler.reputation import ReputationTracker
from app.schemas.dag import TaskNode


@pytest.fixture
async def redis_client():
    client = aioredis.from_url("redis://127.0.0.1:6379/15", decode_responses=True)
    try:
        await client.ping()
    except Exception as exc:
        await client.aclose()
        pytest.skip(f"Redis 未连接: {exc}")
    yield client
    await client.aclose()


def test_cache_key_depends_on_prompt_upstream_and_context_version():
    cache = ResultCache(None, enabled=True)  # type: ignore[arg-type]
    msgs = [{"role": "user", "content": "实现函数 add(a,b)"}]
    up1 = compute_upstream_fingerprints({"n_design": "接口设计v1"})
    k1 = cache.build_key(
        model="m", temperature=0.2, thinking_type=False, messages=msgs,
        upstream_fingerprints=up1, context_version=1,
    )
    k1_same = cache.build_key(
        model="m", temperature=0.2, thinking_type=False, messages=list(msgs),
        upstream_fingerprints=dict(up1), context_version=1,
    )
    assert k1 == k1_same and k1.startswith("llm:cache:") and len(k1.split(":")[-1]) == 64

    # Human edited goal_description -> different key
    k2 = cache.build_key(
        model="m", temperature=0.2, thinking_type=False,
        messages=[{"role": "user", "content": "实现函数 add(a,b) 并处理负数"}],
        upstream_fingerprints=up1, context_version=1,
    )
    assert k2 != k1

    # Upstream artifact modified -> different key even if node prompt unchanged
    up_changed = compute_upstream_fingerprints({"n_design": "接口设计v2(改了字段名)"})
    k3 = cache.build_key(
        model="m", temperature=0.2, thinking_type=False, messages=msgs,
        upstream_fingerprints=up_changed, context_version=1,
    )
    assert k3 != k1

    # context_version bumped -> different key
    k4 = cache.build_key(
        model="m", temperature=0.2, thinking_type=False, messages=msgs,
        upstream_fingerprints=up1, context_version=2,
    )
    assert k4 != k1


@pytest.mark.asyncio
async def test_cache_redis_roundtrip_and_disabled_mode(redis_client):
    settings = get_settings().model_copy(update={"cache_enabled": True})
    cache = ResultCache(redis_client, settings=settings, enabled=True)
    key = cache.build_key(
        model="m", temperature=0.2, thinking_type=False,
        messages=[{"role": "user", "content": "hi"}],
    )
    await cache.invalidate(key)
    assert await cache.get(key) is None
    await cache.set(key, {"solution": "def add(a,b): return a+b", "score": 0.95})
    got = await cache.get(key)
    assert got["score"] == 0.95 and cache.hits >= 1
    await cache.invalidate(key)

    # cache_enabled=False: never hits, never writes (formal benchmark requirement)
    cache_off = ResultCache(redis_client, settings=settings, enabled=False)
    await cache_off.set(key, {"should_not": "persist"})
    assert await cache_off.get(key) is None
    assert await redis_client.get(key) is None


def test_reputation_ewma_values_exact():
    tracker = ReputationTracker(settings=get_settings())
    # init = 0.8, alpha = 0.2
    # 1) pass & critic >= 0.85 -> q=1.0 -> 0.8*0.8 + 0.2*1.0 = 0.84
    import asyncio

    async def run():
        r1 = await tracker.record_first_pass("T-1", "TesterAgent", critic_score=0.90)
        assert r1 == pytest.approx(0.84)
        # 2) retry -> q=0.4 -> 0.8*0.84 + 0.2*0.4 = 0.752
        r2 = await tracker.record_retry("T-1", "TesterAgent")
        assert r2 == pytest.approx(0.752)
        # 3) final fail/takeover -> q=0.2 -> 0.8*0.752 + 0.2*0.2 = 0.6416
        r3 = await tracker.record_final_fail_or_takeover("T-1", "TesterAgent")
        assert r3 == pytest.approx(0.6416)
        # 4) normal pass on fresh agent (critic 0.75 < 0.85) -> q=0.8 -> stays 0.8
        r4 = await tracker.record_first_pass("T-2", "TesterAgent", critic_score=0.75)
        assert r4 == pytest.approx(0.80)
        assert tracker.get_state("T-1").fail_cnt == 2
        assert tracker.get_state("T-1").success_cnt == 1

    asyncio.run(run())


@pytest.mark.asyncio
async def test_reputation_persisted_to_mysql_agent_reputation_table():
    settings = get_settings()
    engine = create_engine(settings.database_url)
    sf = create_session_factory(engine)
    test_agent_id = "pytest_rep_agent_coder_1"
    try:
        async with sf() as db:
            await db.execute(
                delete(AgentReputationRow).where(
                    AgentReputationRow.agent_id == test_agent_id
                )
            )
            await db.commit()
        tracker = ReputationTracker(settings=settings, session_factory=sf)
        await tracker.record_retry(test_agent_id, "CoderAgent")
        async with sf() as db:
            row = await db.get(AgentReputationRow, test_agent_id)
            assert row is not None
            assert row.role == "CoderAgent"
            assert row.reputation == pytest.approx(0.72)
            assert row.fail_cnt == 1
            await db.delete(row)
            await db.commit()
    finally:
        await engine.dispose()


def test_degradation_l1_l2_l3_and_auto_hitl_false_skip():
    def node_at(rc: int, tier: str = "main", max_r: int = 3) -> TaskNode:
        return TaskNode(
            node_id="n", title="t", goal_description="g",
            retry_count=rc, model_tier=tier, max_retries=max_r,
        )

    # L1 first business retry
    p1 = decide_degradation(node_at(0), failure_kind=FailureKind.TEST_FAILED)
    assert p1.action == DegradationAction.L1_RETRY_OTHER_INSTANCE
    assert p1.next_retry_count == 1 and p1.model_tier == "main"

    # L2 after 1st L1 failed -> upgrade main -> pro
    p2 = decide_degradation(node_at(1), failure_kind=FailureKind.TEST_FAILED)
    assert p2.action == DegradationAction.L2_UPGRADE_MODEL
    assert p2.model_tier == "pro" and p2.next_retry_count == 2

    # CapabilityGapError -> L2 cross-role aux immediately
    pg = decide_degradation(node_at(0), failure_kind=FailureKind.CAPABILITY_GAP)
    assert pg.action == DegradationAction.L2_CROSS_ROLE_AUX
    assert pg.allow_aux_fallback is True and pg.next_retry_count == 1

    # Already on pro and failing at L2 -> enable thinking
    p_think = decide_degradation(node_at(1, tier="pro"), failure_kind=FailureKind.CRITIC_LOW)
    assert p_think.use_thinking is True and p_think.model_tier == "pro"

    # L3 auto_hitl=True -> WAITING_HUMAN
    p3 = decide_degradation(node_at(3), failure_kind=FailureKind.TEST_FAILED, auto_hitl=True)
    assert p3.action == DegradationAction.L3_HITL_WAIT

    # auto_hitl=False batch mode -> FAIL_AND_SKIP (node FAILED + downstream SKIPPED)
    p_batch = decide_degradation(node_at(3), failure_kind=FailureKind.TEST_FAILED, auto_hitl=False)
    assert p_batch.action == DegradationAction.FAIL_AND_SKIP

    # A4 ablation (w/o L2): only L1 inplace retries until limit
    pa4 = decide_degradation(node_at(1), failure_kind=FailureKind.TEST_FAILED, l2_enabled=False)
    assert pa4.action == DegradationAction.L1_RETRY_INPLACE
    assert pa4.model_tier == "main" and pa4.allow_aux_fallback is False
