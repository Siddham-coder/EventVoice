"""Application configuration for EventVoice."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "EventVoice"
    app_env: str = "development"
    host: str = "0.0.0.0"
    port: int = 8000

    data_dir: Path = BASE_DIR / "data"
    uploads_dir: Path = BASE_DIR / "uploads"
    database_path: Path = BASE_DIR / "data" / "eventvoice.db"
    secret_key: str = ""

    # Official Wispr Flow Remote MCP server (must NOT have a trailing slash)
    wispr_mcp_server_url: str = "https://api.wisprflow.ai/connect/mcp"
    wispr_oauth_redirect_uri: str = "http://localhost:8000/api/wispr/oauth/callback"
    wispr_oauth_scopes: str = "openid offline_access"
    wispr_request_timeout_seconds: float = 30.0

    # Configurable LLM provider (optional — falls back to clearly labelled deterministic demo mode)
    llm_provider: Literal["auto", "openai", "gemini", "anthropic", "openai_compatible", "none"] = "auto"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = "https://api.openai.com/v1"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-3-5-sonnet-latest"

    @field_validator("wispr_mcp_server_url", mode="before")
    @classmethod
    def strip_trailing_slash(cls, v: str) -> str:
        return (v or "https://api.wisprflow.ai/connect/mcp").strip().rstrip("/")

    def resolved_llm_provider(self) -> str:
        """Return the active AI backend ('openai', 'gemini', 'anthropic', 'openai_compatible', or 'demo')."""
        if self.llm_provider == "none":
            return "demo"
        if self.llm_provider != "auto":
            key_map = {
                "openai": self.openai_api_key,
                "openai_compatible": self.openai_api_key,
                "gemini": self.gemini_api_key,
                "anthropic": self.anthropic_api_key,
            }
            return self.llm_provider if key_map.get(self.llm_provider) else "demo"
        if self.openai_api_key:
            return "openai"
        if self.gemini_api_key:
            return "gemini"
        if self.anthropic_api_key:
            return "anthropic"
        return "demo"


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
settings.uploads_dir.mkdir(parents=True, exist_ok=True)
settings.database_path.parent.mkdir(parents=True, exist_ok=True)
