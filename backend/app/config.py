from pathlib import Path
from typing import List, Optional, Tuple
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]
ENV_PATH = ROOT_DIR / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ENV_PATH),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Primary: OpenAI
    openai_api_key: str = ""
    openai_chat_model: str = "gpt-4o-mini"
    openai_complex_model: str = "gpt-4o"
    openai_embedding_model: str = "text-embedding-3-small"
    openai_base_url: str = ""

    # Optional Free-Tier Alternatives (auto-used if OPENAI_API_KEY is empty)
    gemini_api_key: str = ""
    groq_api_key: str = ""

    database_url: str = f"sqlite:///{(ROOT_DIR / 'credresolve_sales.db').as_posix()}"
    app_env: str = "development"
    port: int = 8000
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000"

    report_webhook_url: str = ""
    auto_scheduler_enabled: bool = True

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def _clean_key(self, k: str) -> str:
        k = (k or "").strip()
        if not k or k.startswith("sk-your") or k.startswith("your-"):
            return ""
        return k

    @property
    def has_llm_key(self) -> bool:
        return bool(
            self._clean_key(self.openai_api_key)
            or self._clean_key(self.gemini_api_key)
            or self._clean_key(self.groq_api_key)
        )

    @property
    def has_openai_key(self) -> bool:
        """True if native OpenAI key is configured (used for OpenAI embeddings) or any compatible LLM key is present."""
        return self.has_llm_key

    @property
    def has_native_openai_embeddings(self) -> bool:
        return bool(self._clean_key(self.openai_api_key) and not self.openai_base_url)

    def resolve_llm_client_config(self) -> Tuple[str, Optional[str], str, str]:
        """Returns (api_key, base_url, fast_model, complex_model) for whichever provider key is set in .env."""
        oa = self._clean_key(self.openai_api_key)
        if oa:
            return (
                oa,
                self.openai_base_url.strip() or None,
                self.openai_chat_model,
                self.openai_complex_model,
            )
        gem = self._clean_key(self.gemini_api_key)
        if gem:
            return (
                gem,
                "https://generativelanguage.googleapis.com/v1beta/openai/",
                "gemini-2.5-flash",
                "gemini-2.5-flash",
            )
        grq = self._clean_key(self.groq_api_key)
        if grq:
            return (
                grq,
                "https://api.groq.com/openai/v1",
                "llama-3.3-70b-versatile",
                "llama-3.3-70b-versatile",
            )
        return ("", None, self.openai_chat_model, self.openai_complex_model)


_cached_settings: Optional[Settings] = None
_cached_env_mtime: Optional[float] = None


def get_settings() -> Settings:
    """Automatically reloads .env whenever it is saved on disk — no server restart required."""
    global _cached_settings, _cached_env_mtime
    mtime = ENV_PATH.stat().st_mtime if ENV_PATH.exists() else None
    if _cached_settings is None or mtime != _cached_env_mtime:
        _cached_settings = Settings()
        _cached_env_mtime = mtime
    return _cached_settings


class RuntimeFaultConfig:
    """In-memory fault injection controller for chaos testing / failure recovery demos."""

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
