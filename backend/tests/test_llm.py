"""Step 1 unit & integration tests for LLMClient, EmbeddingClient and health/db.

Run from backend/:
    .venv/Scripts/python.exe -m pytest tests/test_llm.py
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fakeredis.aioredis import FakeRedis
from openai import RateLimitError
from pydantic import BaseModel
from sqlalchemy import delete, select

from app.core.config import AppSettings, get_settings
from app.core.exceptions import JSONRepairError
from app.db.models import ExecutionLog
from app.db.session import create_engine, create_session_factory
from app.llm import json_repair
from app.llm.deepseek_client import LLMClient
from app.llm.embedding import EmbeddingClient
from app.llm.rate_cost import BEIJING_TZ, RateCostCalculator
from app.schemas.envelope import TokenUsage


def make_openai_response(
    content: str = "hello world",
    prompt_tokens: int = 120,
    completion_tokens: int = 30,
    cached_tokens: int = 50,
) -> SimpleNamespace:
    usage = SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        prompt_cache_hit_tokens=cached_tokens,
    )
    choice = SimpleNamespace(
        message=SimpleNamespace(content=content),
        finish_reason="stop",
    )
    return SimpleNamespace(choices=[choice], usage=usage)


def make_rate_limit_error() -> RateLimitError:
    import httpx

    req = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
    resp = httpx.Response(429, request=req, json={"error": {"message": "rate limit"}})
    return RateLimitError("rate limit exceeded", response=resp, body=None)


def make_test_settings(**overrides) -> AppSettings:
    base = dict(
        deepseek_api_key="sk-test-deepseek",
        siliconflow_api_key="sk-test-siliconflow",
        model_main="deepseek-flash",
        model_pro="deepseek-v4-pro",
        model_light="Qwen/Qwen2.5-7B-Instruct",
        http_retry_times=3,
        temperature=0.2,
        deepseek_thinking_default=False,
        cache_enabled=True,
    )
    base.update(overrides)
    return AppSettings(**base)


def _skip_on_402(exc: Exception) -> None:
    from openai import APIStatusError

    if isinstance(exc, APIStatusError) and exc.status_code == 402:
        pytest.skip(f"云端账户余额不足 (402)，充值后重跑自动真调：{str(exc)[:80]}")


# ---------------------------------------------------------------------------
# LLMClient unit tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_chat_disables_thinking_by_default_and_parses_cache_tokens():
    mock_oai = MagicMock()
    mock_oai.chat.completions.create = AsyncMock(
        return_value=make_openai_response(cached_tokens=80)
    )
    settings = make_test_settings()
    llm = LLMClient(settings, deepseek_client=mock_oai, max_concurrency=5)

    res = await llm.chat([{"role": "user", "content": "你好"}])

    assert res.content == "hello world"
    assert res.thinking_enabled is False
    assert res.token_usage.prompt_tokens == 120
    assert res.token_usage.completion_tokens == 30
    assert res.token_usage.cached_tokens == 80

    kwargs = mock_oai.chat.completions.create.call_args.kwargs
    assert kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
    assert kwargs["temperature"] == 0.2
    assert kwargs["model"] == settings.model_main


@pytest.mark.asyncio
async def test_chat_thinking_enabled_omits_temperature():
    mock_oai = MagicMock()
    mock_oai.chat.completions.create = AsyncMock(return_value=make_openai_response())
    llm = LLMClient(make_test_settings(), deepseek_client=mock_oai)

    res = await llm.chat(
        [{"role": "user", "content": "solve"}], model_tier="pro", thinking_enabled=True
    )

    assert res.thinking_enabled is True
    kwargs = mock_oai.chat.completions.create.call_args.kwargs
    assert kwargs["extra_body"] == {"thinking": {"type": "enabled"}}
    assert "temperature" not in kwargs
    assert kwargs["model"] == "deepseek-v4-pro"


@pytest.mark.asyncio
async def test_chat_retries_on_429_transport_error():
    mock_oai = MagicMock()
    mock_oai.chat.completions.create = AsyncMock(
        side_effect=[make_rate_limit_error(), make_openai_response("recovered")]
    )
    llm = LLMClient(
        make_test_settings(),
        deepseek_client=mock_oai,
        retry_initial_sec=0.01,
        retry_max_sec=0.05,
    )

    res = await llm.chat([{"role": "user", "content": "ping"}])

    assert res.content == "recovered"
    assert mock_oai.chat.completions.create.await_count == 2


@pytest.mark.asyncio
async def test_chat_429_exhausts_http_retry_limit():
    mock_oai = MagicMock()
    mock_oai.chat.completions.create = AsyncMock(
        side_effect=[make_rate_limit_error() for _ in range(5)]
    )
    llm = LLMClient(
        make_test_settings(),
        deepseek_client=mock_oai,
        retry_initial_sec=0.01,
        retry_max_sec=0.05,
    )

    with pytest.raises(RateLimitError):
        await llm.chat([{"role": "user", "content": "ping"}])
    assert mock_oai.chat.completions.create.await_count == 3


# ---------------------------------------------------------------------------
# Cost & JSON repair tests
# ---------------------------------------------------------------------------

def test_rate_cost_cached_vs_uncached_and_peak_window():
    calc = RateCostCalculator()
    usage = TokenUsage(
        prompt_tokens=100_000, completion_tokens=10_000, cached_tokens=40_000, total_tokens=110_000
    )
    # Monday 2026-12-28 10:00 Beijing = peak; 20:00 = off-peak
    peak_t = datetime(2026, 12, 28, 10, 0, tzinfo=BEIJING_TZ)
    off_t = datetime(2026, 12, 28, 20, 0, tzinfo=BEIJING_TZ)
    assert calc.is_peak(peak_t) is True
    assert calc.is_peak(off_t) is False

    # off-peak deepseek-flash: hit=40000*0.02/1e6=0.0008, miss=60000*1.0/1e6=0.06, out=10000*4/1e6=0.04
    off_cost = calc.calc_cost("deepseek-flash", usage, off_t)
    assert abs(off_cost - 0.1008) < 1e-6
    # peak cost should be double (0.2016)
    peak_cost = calc.calc_cost("deepseek-flash", usage, peak_t)
    assert abs(peak_cost - 0.2016) < 1e-6


def test_json_repair_handles_fences_trailing_commas_and_rejects_garbage():
    text = """模型思考说明...
```json
{"root_goal": "test", "nodes": [{"id": "n1",},],}
```
"""
    parsed = json_repair.loads(text)
    assert parsed["root_goal"] == "test"
    assert parsed["nodes"][0]["id"] == "n1"

    with pytest.raises(JSONRepairError):
        json_repair.loads("完全不是 JSON 的回答")


class _MiniSchema(BaseModel):
    title: str


@pytest.mark.asyncio
async def test_chat_json_repairs_invalid_json_via_feedback():
    mock_oai = MagicMock()
    mock_oai.chat.completions.create = AsyncMock(
        side_effect=[
            make_openai_response('{"title": "a",}', prompt_tokens=10, completion_tokens=5, cached_tokens=0),
            make_openai_response('{"title": "限流器"}', prompt_tokens=20, completion_tokens=8, cached_tokens=0),
        ]
    )
    llm = LLMClient(
        make_test_settings(),
        deepseek_client=mock_oai,
        retry_initial_sec=0.01,
        retry_max_sec=0.05,
    )
    # First response '{"title": "a",}' actually parses after trailing comma fix;
    # use truly broken JSON for first response to force feedback loop:
    mock_oai.chat.completions.create = AsyncMock(
        side_effect=[
            make_openai_response('{broken: [json', prompt_tokens=10, completion_tokens=5, cached_tokens=0),
            make_openai_response('{"title": "限流器"}', prompt_tokens=20, completion_tokens=8, cached_tokens=0),
        ]
    )
    result, llm_res = await llm.chat_json(
        [{"role": "user", "content": "输出 title"}], schema=_MiniSchema, max_repairs=2
    )

    assert isinstance(result, _MiniSchema)
    assert result.title == "限流器"
    assert llm_res.repair_attempts == 1
    assert llm_res.token_usage.prompt_tokens == 30  # accumulated across attempts
    assert llm_res.token_usage.completion_tokens == 13


@pytest.mark.asyncio
async def test_chat_json_raises_after_max_repairs_exceeded():
    mock_oai = MagicMock()
    mock_oai.chat.completions.create = AsyncMock(
        return_value=make_openai_response("still not json")
    )
    llm = LLMClient(make_test_settings(), deepseek_client=mock_oai)
    with pytest.raises(JSONRepairError):
        await llm.chat_json([{"role": "user", "content": "x"}], schema=_MiniSchema, max_repairs=2)
    assert mock_oai.chat.completions.create.await_count == 3


# ---------------------------------------------------------------------------
# EmbeddingClient unit tests (bge-m3 1024-dim + Redis cache)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_embedding_returns_1024_dim_and_uses_redis_cache():
    vector = [0.01 * (i % 7) for i in range(1024)]
    mock_sf = MagicMock()
    mock_sf.embeddings.create = AsyncMock(
        return_value=SimpleNamespace(data=[SimpleNamespace(embedding=vector)])
    )
    fake_redis = FakeRedis(decode_responses=True)
    settings = make_test_settings(cache_enabled=True)
    emb = EmbeddingClient(settings, client=mock_sf, redis_client=fake_redis)

    v1 = await emb.embed("滑动窗口限流器设计")
    v2 = await emb.embed("滑动窗口限流器设计")

    assert len(v1) == 1024 and len(v2) == 1024
    assert v1 == v2
    assert mock_sf.embeddings.create.await_count == 1  # second call served by Redis cache
    assert 0.0 <= emb.similarity_01(v1, v2) <= 1.0
    await fake_redis.aclose()


# ---------------------------------------------------------------------------
# Real MySQL integration test (Step 1 DoD: token usage row persisted)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_db_persists_llm_usage_record_with_tokens():
    from sqlalchemy import text

    settings = get_settings()
    engine = create_engine(settings.database_url)
    try:
        async with engine.connect() as conn:
            await asyncio.wait_for(conn.execute(text("SELECT 1")), timeout=3.0)
    except Exception:
        await engine.dispose()
        pytest.skip("MySQL 未启动（执行 docker compose up -d 并迁移后此用例将真实写入验证）")
    session_factory = create_session_factory(engine)

    mock_oai = MagicMock()
    mock_oai.chat.completions.create = AsyncMock(
        return_value=make_openai_response(
            "ok", prompt_tokens=256, completion_tokens=64, cached_tokens=128
        )
    )
    llm = LLMClient(settings, deepseek_client=mock_oai, session_factory=session_factory)

    test_job = "test_step1_llm_log"
    try:
        async with session_factory() as db:
            await db.execute(delete(ExecutionLog).where(ExecutionLog.job_id == test_job))
            await db.commit()

        await llm.chat(
            [{"role": "user", "content": "记录一次 token 调用"}],
            model="deepseek-flash",
            log_context={"job_id": test_job, "node_id": "node_llm_test", "action": "LLM_TEST"},
        )

        async with session_factory() as db:
            rows = (
                (await db.execute(select(ExecutionLog).where(ExecutionLog.job_id == test_job)))
                .scalars()
                .all()
            )
        assert len(rows) == 1
        row = rows[0]
        assert row.prompt_tokens == 256
        assert row.completion_tokens == 64
        assert row.cached_tokens == 128
        assert row.cost_yuan >= 0
    finally:
        async with session_factory() as db:
            await db.execute(delete(ExecutionLog).where(ExecutionLog.job_id == test_job))
            await db.commit()
        await engine.dispose()


# ---------------------------------------------------------------------------
# Live cloud API tests (auto-enabled once real API keys are filled in .env)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.skipif(
    not get_settings().main_chat_key_ready,
    reason="未配置真实主推理 API Key（填入 .env 后自动执行真调验证）",
)
async def test_live_deepseek_chat():
    settings = get_settings()
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    test_job = "test_step1_live_chat"
    try:
        llm = LLMClient(settings, session_factory=session_factory)
        async with session_factory() as db:
            await db.execute(delete(ExecutionLog).where(ExecutionLog.job_id == test_job))
            await db.commit()

        try:
            res = await llm.chat(
                [{"role": "user", "content": "只回复两个字：就绪"}],
                thinking_enabled=False,
                log_context={"job_id": test_job, "node_id": "live_chat", "action": "LIVE_CHAT"},
            )
        except Exception as exc:
            _skip_on_402(exc)
            raise
        assert res.thinking_enabled is False
        assert res.content.strip()
        assert res.token_usage.prompt_tokens > 0
        assert res.token_usage.completion_tokens > 0

        # 真实计费流水落库校验（含 token 与 cost_yuan）
        async with session_factory() as db:
            row = (
                await db.execute(
                    select(ExecutionLog).where(ExecutionLog.job_id == test_job)
                )
            ).scalars().one()
        assert row.prompt_tokens == res.token_usage.prompt_tokens
        assert row.completion_tokens == res.token_usage.completion_tokens
        assert row.cost_yuan > 0

        # 真调 JSON 模式校验（Planner 依赖的能力）
        parsed, _ = await llm.chat_json(
            [{"role": "user", "content": '返回 JSON {"ok": true}，不要多余内容'}],
            max_repairs=1,
        )
        assert parsed.get("ok") is True
    finally:
        async with session_factory() as db:
            await db.execute(delete(ExecutionLog).where(ExecutionLog.job_id == test_job))
            await db.commit()
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.skipif(
    not get_settings().has_siliconflow_key,
    reason="未配置真实 SILICONFLOW_API_KEY（填入 .env 后自动执行真调验证）",
)
async def test_live_siliconflow_embedding_1024_dim():
    from app.db.session import create_redis_client

    settings = get_settings()
    redis = create_redis_client(settings.redis_url)
    try:
        emb = EmbeddingClient(settings, redis_client=redis)
        try:
            vec = await emb.embed("多智能体动态任务调度")
        except Exception as exc:
            _skip_on_402(exc)
            raise
        assert len(vec) == 1024
    finally:
        await redis.aclose()
