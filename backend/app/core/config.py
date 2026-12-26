"""Application settings: .env + config/settings.yaml + environment variable overrides."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent
SETTINGS_YAML_PATH = BACKEND_DIR / "config" / "settings.yaml"
PRICING_YAML_PATH = BACKEND_DIR / "config" / "pricing.yaml"

# AMD Token Lab chat models verified via GET /v1/models (2026-12-24); decision-only endpoints excluded.
TOKENLAB_CHAT_MODELS = frozenset({
    "DeepSeek-V4.1-Flash", "DeepSeek-V4-Flash", "Qwen4-35B-A3B", "Qwen3.8-27B",
    "Gemma-4-31B-IT", "MiniCPM5-2B", "MiniCPM-V-4.7-1B", "MiniCPM-V-4.7-35B-A3B",
    "GLM-5.3-Flash", "Muse-Glimmer-1.5-30B", "Patram1.5-7B",
})


class AppSettings(BaseSettings):
    """Typed application settings.

    Load priority (low -> high):
        defaults < config/settings.yaml < .env < OS environment variables
    """

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- API keys & endpoints ---
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    model_main: str = "deepseek-flash"
    model_pro: str = "deepseek-v4-pro"
    deepseek_thinking_default: bool = False

    siliconflow_api_key: str = ""
    siliconflow_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_model: str = "BAAI/bge-m3"
    model_light: str = "Qwen/Qwen2.5-7B-Instruct"

    # AMD Token Lab (OpenAI-compatible chat endpoint; tl- key, no /v1/embeddings)
    tokenlab_api_key: str = ""
    tokenlab_base_url: str = "https://api.tokenlab.amd.com/v1"
    embedding_local_fallback: bool = True

    # --- Storage ---
    database_url: str = "mysql+aiomysql://root:dev123456@127.0.0.1:3307/mscheduler"
    redis_url: str = "redis://:devredis123@127.0.0.1:6379/0"

    # --- Sandbox & behaviour toggles ---
    sandbox_mode: str = "docker"
    auto_hitl: bool = True
    inject_failure: bool = False
    cache_enabled: bool = True
    max_batch_cost_yuan: float = 120.0
    resume_incomplete_jobs: bool = True

    # --- Algorithm parameters from config/settings.yaml (§1.5) ---
    w_cap: float = 0.40
    w_rep: float = 0.25
    w_load: float = 0.25
    w_sem: float = 0.10
    theta_cap: float = 0.60
    theta_critic: float = 0.70
    max_retries: int = 3
    rep_init: float = 0.80
    ewma_alpha: float = 0.20
    agent_slots: int = 2
    slot_lease_sec: int = 180
    http_retry_times: int = 3
    temperature: float = 0.2
    llm_max_concurrency: int = 20
    emb_cache_ttl_sec: int = 7 * 24 * 3600
    llm_cache_ttl_sec: int = 24 * 3600

    # Paths
    backend_dir: Path = Field(default=BACKEND_DIR)
    project_root: Path = Field(default=PROJECT_ROOT)

    def model_post_init(self, __context: Any) -> None:
        # Merge values from config/settings.yaml for keys not explicitly set via env/.env.
        if SETTINGS_YAML_PATH.exists():
            data = yaml.safe_load(SETTINGS_YAML_PATH.read_text(encoding="utf-8")) or {}
            env_keys = {k.lower() for k in self.model_fields_set}
            for key, value in data.items():
                if key in type(self).model_fields and key not in env_keys:
                    object.__setattr__(self, key, value)

    @property
    def has_deepseek_key(self) -> bool:
        k = (self.deepseek_api_key or "").strip()
        return bool(k) and not k.startswith("sk-your-")

    @property
    def has_siliconflow_key(self) -> bool:
        k = (self.siliconflow_api_key or "").strip()
        return bool(k) and not k.startswith("sk-your-")

    @property
    def has_tokenlab_key(self) -> bool:
        k = (self.tokenlab_api_key or "").strip()
        return bool(k) and not k.startswith("tl-your-")

    @property
    def main_chat_key_ready(self) -> bool:
        """主推理通道 Key 是否就绪：Token Lab 模型优先，否则含 '/' 走硅基流动，其余走 DeepSeek 官方。"""
        if self.has_tokenlab_key and self.model_main in TOKENLAB_CHAT_MODELS:
            return True
        if "/" in self.model_main:
            return self.has_siliconflow_key
        return self.has_deepseek_key


@lru_cache
def get_settings() -> AppSettings:
    return AppSettings()
