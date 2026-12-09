"""All settings come from .env (or real environment variables)."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

AGENT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(AGENT_ROOT / ".env"), extra="ignore", case_sensitive=False
    )

    backend_url: str = "http://127.0.0.1:5000"

    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    ai_model_fast: str = "qwen3:1.7b"
    ai_model_main: str = "qwen3:4b"
    mock_llm: bool = False
    llm_timeout_s: float = 120.0
    llm_num_ctx: int = 2048
    llm_ollama_options: str = "auto"

    high_risk_amount: float = 5000.0
    confidence_threshold: float = 0.7
    max_tool_calls: int = Field(5, ge=1)
    max_input_chars: int = 500

    tool_timeout_s: float = 10.0
    tool_retries: int = 2
    tool_backoff_s: float = 0.3
    breaker_failures: int = 3
    breaker_reset_s: float = 30.0
    idempotency_window_s: int = 600

    daily_cost_limit_usd: float = 1.0
    cost_per_1k_tokens_usd: float = 0.0
    alert_tokens_per_request: int = 2000
    alert_max_iterations: int = 7

    langchain_tracing_v2: bool = False
    langchain_api_key: str = ""
    langchain_project: str = "smartbudget-agent"

    data_dir: str = "./data"

    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir)
        if not p.is_absolute():
            p = AGENT_ROOT / p
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def audit_db(self) -> Path:
        return self.data_path / "agent.sqlite"

    @property
    def checkpoint_db(self) -> Path:
        return self.data_path / "checkpoints.sqlite"

    @property
    def trace_file(self) -> Path:
        return self.data_path / "trace.jsonl"

    @property
    def send_ollama_options(self) -> bool:
        mode = self.llm_ollama_options.lower()
        if mode == "auto":
            return ":11434" in self.llm_base_url
        return mode in ("1", "true", "yes", "on")


@lru_cache
def get_settings() -> Settings:
    return Settings()


def apply_langsmith_env(s: Settings) -> bool:
    """Export tracing settings (pydantic does not write .env into os.environ).

    Returns True only if tracing is on AND a key is present.
    """
    on = s.langchain_tracing_v2 and bool(s.langchain_api_key)
    for prefix in ("LANGCHAIN", "LANGSMITH"):
        os.environ[f"{prefix}_TRACING_V2" if prefix == "LANGCHAIN" else f"{prefix}_TRACING"] = (
            "true" if on else "false"
        )
        if on:
            os.environ[f"{prefix}_API_KEY"] = s.langchain_api_key
            os.environ[f"{prefix}_PROJECT"] = s.langchain_project
    return on
