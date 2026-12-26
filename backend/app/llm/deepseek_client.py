"""Unified cloud LLM client (DeepSeek main/pro + SiliconFlow light fallback).

Responsibilities (§6.3):
- OpenAI-compatible AsyncOpenAI protocol for both providers.
- Explicit thinking mode switch: extra_body={"thinking": {"type": "disabled"}} by default
  so temperature stays effective and responses stay deterministic/fast.
- L0 transport-level tenacity retries (timeout / connection / 429 / 5xx) with exponential
  backoff + jitter (1s -> 2s -> ... capped at 16s), never consuming business retry_count.
- Token accounting including prompt_cache_hit_tokens (cached_tokens) and RMB cost via pricing.yaml.
- Global asyncio.Semaphore concurrency gate.
- Optional persistence of every call's usage into execution_logs.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, TypeVar

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    InternalServerError,
    RateLimitError,
)
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from app.core.config import TOKENLAB_CHAT_MODELS, AppSettings, get_settings
from app.core.exceptions import ConfigurationError
from app.db.crud import save_execution_log
from app.llm import json_repair
from app.llm.rate_cost import RateCostCalculator
from app.schemas.envelope import TokenUsage

logger = logging.getLogger(__name__)

L0_RETRY_EXCEPTIONS = (
    APITimeoutError,
    APIConnectionError,
    RateLimitError,
    InternalServerError,
)
TModel = TypeVar("TModel", bound=BaseModel)


@dataclass
class LLMResult:
    content: str
    model: str
    token_usage: TokenUsage = field(default_factory=TokenUsage)
    cost_yuan: float = 0.0
    latency_ms: int = 0
    thinking_enabled: bool = False
    finish_reason: str = ""
    repair_attempts: int = 0


class LLMClient:
    def __init__(
        self,
        settings: AppSettings | None = None,
        *,
        deepseek_client: AsyncOpenAI | None = None,
        siliconflow_client: AsyncOpenAI | None = None,
        tokenlab_client: AsyncOpenAI | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        pricing: RateCostCalculator | None = None,
        retry_initial_sec: float = 1.0,
        retry_max_sec: float = 16.0,
        max_concurrency: int | None = None,
        usage_recorder: Callable[..., Any] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._deepseek_client = deepseek_client
        self._siliconflow_client = siliconflow_client
        self._tokenlab_client = tokenlab_client
        self.session_factory = session_factory
        self.pricing = pricing or RateCostCalculator()
        self.retry_initial_sec = retry_initial_sec
        self.retry_max_sec = retry_max_sec
        self._semaphore = asyncio.Semaphore(
            max_concurrency or self.settings.llm_max_concurrency
        )
        self._usage_recorder = usage_recorder

    def _ds(self) -> AsyncOpenAI:
        if self._deepseek_client is None:
            if not self.settings.has_deepseek_key:
                raise ConfigurationError(
                    "DEEPSEEK_API_KEY 未配置（或为占位符），请在 mascheduler/.env 中填写真实 Key"
                )
            self._deepseek_client = AsyncOpenAI(
                api_key=self.settings.deepseek_api_key,
                base_url=self.settings.deepseek_base_url,
                timeout=120.0,
                max_retries=0,  # L0 retries handled solely by our tenacity policy
            )
        return self._deepseek_client

    def _sf(self) -> AsyncOpenAI:
        if self._siliconflow_client is None:
            if not self.settings.has_siliconflow_key:
                raise ConfigurationError(
                    "SILICONFLOW_API_KEY 未配置（或为占位符），请在 mascheduler/.env 中填写真实 Key"
                )
            self._siliconflow_client = AsyncOpenAI(
                api_key=self.settings.siliconflow_api_key,
                base_url=self.settings.siliconflow_base_url,
                timeout=120.0,
                max_retries=0,
            )
        return self._siliconflow_client

    def _tl(self) -> AsyncOpenAI:
        if self._tokenlab_client is None:
            if not self.settings.has_tokenlab_key:
                raise ConfigurationError(
                    "TOKENLAB_API_KEY 未配置（或为占位符），请在 mascheduler/.env 中填写真实 Key"
                )
            self._tokenlab_client = AsyncOpenAI(
                api_key=self.settings.tokenlab_api_key,
                base_url=self.settings.tokenlab_base_url,
                timeout=120.0,
                max_retries=0,
            )
        return self._tokenlab_client

    def model_for(self, tier: str = "main") -> str:
        return {
            "main": self.settings.model_main,
            "pro": self.settings.model_pro,
            "light": self.settings.model_light,
        }.get(tier, self.settings.model_main)

    def _provider_for(self, model: str, tier: str) -> str:
        # AMD Token Lab 模型（tl- Key）优先；
        # 厂商前缀模型 ID（含 '/'，如 deepseek-ai/DeepSeek-V4.1-Flash、Qwen/...）走硅基流动通道；
        # 官方短模型名（如 deepseek-flash、deepseek-v4-pro）走 DeepSeek 官方通道。
        if self.settings.has_tokenlab_key and model in TOKENLAB_CHAT_MODELS:
            return "tokenlab"
        if tier == "light" or model == self.settings.model_light or "/" in model:
            return "siliconflow"
        return "deepseek"

    @staticmethod
    def _parse_usage(resp: Any) -> TokenUsage:
        usage = getattr(resp, "usage", None)
        if usage is None:
            return TokenUsage()
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        cached = getattr(usage, "prompt_cache_hit_tokens", None)
        if cached is None:
            details = getattr(usage, "prompt_tokens_details", None)
            cached = getattr(details, "cached_tokens", 0) if details is not None else 0
        cached = int(cached or 0)
        total = int(getattr(usage, "total_tokens", 0) or (prompt_tokens + completion_tokens))
        return TokenUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached,
            total_tokens=total,
        )

    def _build_request_kwargs(
        self,
        *,
        model: str,
        provider: str,
        messages: list[dict[str, Any]],
        temperature: float | None,
        thinking_enabled: bool | None,
        response_format: dict[str, str] | None,
        max_tokens: int | None,
    ) -> dict[str, Any]:
        thinking = (
            self.settings.deepseek_thinking_default
            if thinking_enabled is None
            else thinking_enabled
        )
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
        }
        # DeepSeek 系模型（无论 DeepSeek 官方还是硅基流动托管的 deepseek-ai/*）均兼容
        # extra_body={"thinking": {"type": ...}}（硅基流动实测 reasoning_tokens=0 生效）；
        # 思考开启时忽略 temperature，关闭时显式传 temperature 保证可复现（§2.4）。
        if provider == "tokenlab":
            # Token Lab 不接受 DeepSeek 官方的 extra_body.thinking 字段；
            # 用 reasoning_effort 实现 L2 攻坚升级，常规节点仍显式 temperature=0.2。
            if thinking and "deepseek" in model.lower():
                kwargs["extra_body"] = {"reasoning_effort": "medium"}
            else:
                kwargs["temperature"] = (
                    temperature if temperature is not None else self.settings.temperature
                )
        elif "deepseek" in model.lower():
            kwargs["extra_body"] = {
                "thinking": {"type": "enabled" if thinking else "disabled"}
            }
            if not thinking:
                kwargs["temperature"] = (
                    temperature if temperature is not None else self.settings.temperature
                )
        else:
            # 非 DeepSeek 轻量模型（如 Qwen）：直接传 temperature
            kwargs["temperature"] = (
                temperature if temperature is not None else self.settings.temperature
            )
        if response_format is not None:
            kwargs["response_format"] = response_format
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        return kwargs

    async def _chat_once(
        self,
        kwargs: dict[str, Any],
        provider: str,
        timeout_sec: float,
    ) -> LLMResult:
        client = (
            self._tl() if provider == "tokenlab"
            else (self._ds() if provider == "deepseek" else self._sf())
        )
        model = kwargs["model"]
        t0 = time.perf_counter()
        async with self._semaphore:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self.settings.http_retry_times),
                wait=wait_exponential_jitter(
                    multiplier=self.retry_initial_sec, max=self.retry_max_sec
                ),
                retry=retry_if_exception_type(L0_RETRY_EXCEPTIONS),
                reraise=True,
            ):
                with attempt:
                    try:
                        resp = await client.chat.completions.create(
                            **kwargs, timeout=timeout_sec
                        )
                    except APIStatusError as exc:
                        if exc.status_code in (401, 402):
                            raise ConfigurationError(
                                f"云端 API 拒绝访问（HTTP {exc.status_code}），请检查 Key 或账户余额后重试"
                            ) from exc
                        # Retry 429 / 5xx even if SDK mapped to generic APIStatusError
                        if exc.status_code == 429 or 500 <= exc.status_code < 600:
                            raise InternalServerError(
                                message=str(exc), response=exc.response, body=exc.body
                            ) from exc
                        raise
        latency_ms = int((time.perf_counter() - t0) * 1000)
        content = ""
        finish_reason = ""
        if getattr(resp, "choices", None):
            choice = resp.choices[0]
            content = getattr(choice.message, "content", None) or ""
            finish_reason = getattr(choice, "finish_reason", "") or ""

        usage = self._parse_usage(resp)
        cost = self.pricing.calc_cost(model, usage)
        if provider == "tokenlab":
            # Token Lab 在 usage.cost 中直接返回消耗的免费额度点数（非人民币）；
            # 统一写入 cost_yuan 字段仅用于预算账本与成本遥测口径一致。
            points = getattr(getattr(resp, "usage", None), "cost", None)
            if points is not None:
                cost = round(float(points), 8)
        thinking = False
        extra = kwargs.get("extra_body") or {}
        if isinstance(extra, dict):
            thinking = extra.get("thinking", {}).get("type") == "enabled" or extra.get("reasoning_effort") is not None

        return LLMResult(
            content=content,
            model=model,
            token_usage=usage,
            cost_yuan=cost,
            latency_ms=latency_ms,
            thinking_enabled=thinking,
            finish_reason=finish_reason,
        )

    async def _record_usage(
        self,
        result: LLMResult,
        messages: list[dict[str, Any]],
        log_context: dict[str, Any] | None,
    ) -> None:
        ctx = log_context or {}
        action = ctx.get("action", "LLM_CALL")
        try:
            if self._usage_recorder is not None:
                await self._usage_recorder(result, messages, ctx)
                return
            if self.session_factory is not None:
                async with self.session_factory() as db:
                    await save_execution_log(
                        db,
                        job_id=ctx.get("job_id"),
                        node_id=ctx.get("node_id"),
                        attempt_no=ctx.get("attempt_no", 1),
                        agent_id=ctx.get("agent_id"),
                        action=action,
                        prompt_text=str(messages),
                        response_text=result.content,
                        usage=result.token_usage,
                        cost_yuan=result.cost_yuan,
                        latency_ms=result.latency_ms,
                        verdict_json={"model": result.model, "thinking": result.thinking_enabled},
                    )
        except Exception as exc:  # logging failure should never crash business flow
            logger.warning("Failed to persist LLM usage log: %s", exc)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        model_tier: str = "main",
        temperature: float | None = None,
        thinking_enabled: bool | None = None,
        response_format: dict[str, str] | None = None,
        max_tokens: int | None = None,
        timeout_sec: float = 120.0,
        log_context: dict[str, Any] | None = None,
    ) -> LLMResult:
        resolved_model = model or self.model_for(model_tier)
        provider = self._provider_for(resolved_model, model_tier)
        kwargs = self._build_request_kwargs(
            model=resolved_model,
            provider=provider,
            messages=messages,
            temperature=temperature,
            thinking_enabled=thinking_enabled,
            response_format=response_format,
            max_tokens=max_tokens,
        )
        result = await self._chat_once(kwargs, provider, timeout_sec)
        await self._record_usage(result, messages, log_context)
        return result

    async def chat_json(
        self,
        messages: list[dict[str, Any]],
        *,
        schema: type[TModel] | None = None,
        model: str | None = None,
        model_tier: str = "main",
        thinking_enabled: bool | None = False,
        max_repairs: int = 2,
        log_context: dict[str, Any] | None = None,
    ) -> tuple[Any, LLMResult]:
        """Call LLM in JSON mode, repair invalid JSON or Pydantic errors via feedback.

        Retries up to `max_repairs` corrective prompts (§3.1). Token usage and cost
        are accumulated across all attempts into the returned LLMResult.
        """
        work_messages = list(messages)
        agg_usage = TokenUsage()
        agg_cost = 0.0
        agg_latency = 0

        for attempt in range(max_repairs + 1):
            res = await self.chat(
                work_messages,
                model=model,
                model_tier=model_tier,
                thinking_enabled=thinking_enabled,
                response_format={"type": "json_object"},
                log_context=log_context,
            )
            agg_usage.prompt_tokens += res.token_usage.prompt_tokens
            agg_usage.completion_tokens += res.token_usage.completion_tokens
            agg_usage.cached_tokens += res.token_usage.cached_tokens
            agg_usage.total_tokens += res.token_usage.total_tokens
            agg_cost += res.cost_yuan
            agg_latency += res.latency_ms

            try:
                parsed = json_repair.loads(res.content)
                if schema is not None:
                    if not isinstance(parsed, dict):
                        raise ValueError("期望 JSON 对象，但得到非字典结构")
                    validated = schema.model_validate(parsed)
                else:
                    validated = parsed
                res.token_usage = agg_usage
                res.cost_yuan = round(agg_cost, 8)
                res.latency_ms = agg_latency
                res.repair_attempts = attempt
                return validated, res
            except Exception as exc:
                if attempt >= max_repairs:
                    res.token_usage = agg_usage
                    res.cost_yuan = round(agg_cost, 8)
                    res.latency_ms = agg_latency
                    raise
                work_messages = work_messages + [
                    {"role": "assistant", "content": res.content},
                    {
                        "role": "user",
                        "content": (
                            "你上一次的输出未通过 JSON/Pydantic 校验，错误信息如下：\n"
                            f"{str(exc)[:1500]}\n"
                            "请只输出修正后的完整合法 JSON（不要输出解释文字或 Markdown 代码块）。"
                        ),
                    },
                ]
        raise AssertionError("unreachable")
