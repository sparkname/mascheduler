"""Token cost calculation based on config/pricing.yaml (§6.3, §12.2)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from app.core.config import PRICING_YAML_PATH
from app.schemas.envelope import TokenUsage

# 中国标准时间固定 UTC+8（无夏令时），避免依赖系统时区库
BEIJING_TZ = timezone(timedelta(hours=8))


class RateCostCalculator:
    def __init__(self, pricing_path: Path | str = PRICING_YAML_PATH) -> None:
        raw = yaml.safe_load(Path(pricing_path).read_text(encoding="utf-8"))
        self.models: dict[str, Any] = raw.get("models", {})
        self.peak_windows: dict[str, Any] = raw.get(
            "peak_windows",
            {"weekdays": [0, 1, 2, 3, 4], "hours": [[9, 12], [14, 18]]},
        )

    def is_peak(self, at_time: datetime | None = None) -> bool:
        now = (at_time or datetime.now(BEIJING_TZ)).astimezone(BEIJING_TZ)
        if now.weekday() not in self.peak_windows.get("weekdays", [0, 1, 2, 3, 4]):
            return False
        hour = now.hour
        return any(start <= hour < end for start, end in self.peak_windows.get("hours", []))

    def calc_cost(
        self,
        model: str,
        usage: TokenUsage,
        at_time: datetime | None = None,
    ) -> float:
        """Calculate RMB cost for a single call.

        cached_tokens (prompt_cache_hit_tokens) are billed at the cache-hit input rate,
        remaining prompt tokens at the cache-miss rate, and completion tokens at output rate.
        """
        spec = self.models.get(model)
        if spec is None:
            return 0.0
        if "flat" in spec:
            tier = spec["flat"]
        else:
            tier = spec["peak" if self.is_peak(at_time) else "off_peak"]

        hit = min(max(0, usage.cached_tokens), max(0, usage.prompt_tokens))
        miss = max(0, usage.prompt_tokens - hit)
        cost = (
            hit * tier["input_cache_hit"]
            + miss * tier["input_cache_miss"]
            + max(0, usage.completion_tokens) * tier["output"]
        ) / 1_000_000
        return round(cost, 8)
