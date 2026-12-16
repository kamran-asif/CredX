from functools import lru_cache
from pathlib import Path
from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openai_api_key: str = ""
    openai_chat_model: str = "gpt-4o-mini"
    openai_complex_model: str = "gpt-4o"
    openai_embedding_model: str = "text-embedding-3-small"

    database_url: str = f"sqlite:///{(ROOT_DIR / 'credresolve_sales.db').as_posix()}"
    app_env: str = "development"
    port: int = 8000
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000"

    report_webhook_url: str = ""
    auto_scheduler_enabled: bool = True

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def has_openai_key(self) -> bool:
        return bool(self.openai_api_key and self.openai_api_key.strip() and not self.openai_api_key.startswith("sk-your"))


@lru_cache
def get_settings() -> Settings:
    return Settings()


class RuntimeFaultConfig:
    """In-memory fault injection controller for live chaos testing / failure recovery demos."""

    def __init__(self) -> None:
        self.simulate_llm_failure: bool = False
        self.simulate_crm_api_failure: bool = False
        self.simulate_high_latency_ms: int = 0
        self.force_fallback_mode: bool = False

    def to_dict(self) -> dict:
        return {
            "simulate_llm_failure": self.simulate_llm_failure,
            "simulate_crm_api_failure": self.simulate_crm_api_failure,
            "simulate_high_latency_ms": self.simulate_high_latency_ms,
            "force_fallback_mode": self.force_fallback_mode,
        }


fault_config = RuntimeFaultConfig()
