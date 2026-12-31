"""Framework configuration loaded from environment variables."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class HarnessSettings(BaseSettings):
    """Runtime and persistence configuration for the Agentic Harness."""

    model_config = SettingsConfigDict(
        env_prefix="HARNESS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "sqlite+aiosqlite:///./data/harness.db"
    default_lease_seconds: int = 60
    default_owner_id: str = "local-default-user"
    auth_secret: str = "dev-harness-secret-change-in-prod"
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    # Configurable model names (never hardcoded in business logic)
    groq_fast_model: str = "llama-3.1-8b-instant"
    groq_reasoning_model: str = "llama-3.3-70b-versatile"
    openrouter_fast_model: str = "meta-llama/llama-3.1-8b-instruct:free"
    openrouter_reasoning_model: str = "meta-llama/llama-3.3-70b-instruct:free"
    local_model_base_url: str = "http://localhost:11434/v1"
    embedding_model_name: str = "BAAI/bge-small-en-v1.5"

    # Background autonomous discovery & apply scheduler (off by default for tests/local safety)
    auto_schedule_enabled: bool = False
    discovery_interval_hours: float = 6.0
