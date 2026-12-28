"""Environment-based configuration. Secrets are SecretStr so they never appear in logs."""

from datetime import date
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import BeforeValidator, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
REPO_ROOT = Path(__file__).resolve().parents[2]


def _blank_to_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


class AppSettings(BaseSettings):
    """Common to every process. The web backend must work without any Odoo credentials."""

    # hide_input_in_errors: a validation error must not echo a secret.
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        extra="ignore",
        hide_input_in_errors=True,
        env_ignore_empty=True,
    )

    app_env: Literal["development", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @model_validator(mode="after")
    def _production_rules(self) -> Self:
        if self.app_env == "production" and self.log_level == "DEBUG":
            raise ValueError("LOG_LEVEL=DEBUG is not allowed in production")
        return self


class McpClientSettings(AppSettings):
    """What a client of the MCP server needs: no Odoo credentials."""

    mcp_url: str = "http://127.0.0.1:8100/mcp"
    mcp_service_token: SecretStr = Field(min_length=32)


class AiSettings(McpClientSettings):
    """Which AI answers. Accounting data needed for an answer is sent to this provider."""

    ai_provider: Literal["claude", "claude_pro", "openai"] = "claude"
    anthropic_api_key: SecretStr | None = None
    claude_model: str = "claude-opus-5-6"
    claude_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    claude_pro_model: str | None = None  # empty: the default model of your plan
    openai_api_key: SecretStr | None = None
    openai_model: str | None = None  # no default: choose one your OpenAI account offers

    @model_validator(mode="after")
    def _provider_is_configured(self) -> Self:
        if self.ai_provider == "claude" and not self.anthropic_api_key:
            raise ValueError("ANTHROPIC_API_KEY is required when AI_PROVIDER=claude")
        if self.ai_provider == "claude_pro" and self.app_env == "production":
            raise ValueError(
                "AI_PROVIDER=claude_pro is only for one person on their own computer. "
                "In production set AI_PROVIDER=claude and ANTHROPIC_API_KEY"
            )
        if self.ai_provider == "openai" and not (self.openai_api_key and self.openai_model):
            raise ValueError("OPENAI_API_KEY and OPENAI_MODEL are required for AI_PROVIDER=openai")
        return self


class DatabaseSettings(AppSettings):
    # Users and chat history. For PostgreSQL: postgresql+asyncpg://... (install asyncpg).
    database_url: SecretStr = SecretStr(f"sqlite+aiosqlite:///{REPO_ROOT / 'data' / 'app.db'}")


class WebSettings(AiSettings, DatabaseSettings):
    """The web backend: AI and chat history, but no Odoo credentials."""

    session_hours: int = Field(default=12, ge=1, le=720)
    # Host names in the address of the app, comma-separated (DNS rebinding protection).
    web_allowed_hosts: str = "127.0.0.1,localhost"
    # Per user. Each question is billed by the AI provider.
    questions_per_minute: int = Field(default=10, ge=1)
    questions_per_day: int = Field(default=200, ge=1)


class OdooSettings(AppSettings):
    odoo_url: str
    odoo_database: str = Field(min_length=1)
    odoo_api_key: SecretStr = Field(min_length=1)
    odoo_api_key_expires_on: Annotated[date | None, BeforeValidator(_blank_to_none)] = None
    odoo_timeout_seconds: float = Field(default=30, gt=0, le=300)

    @field_validator("odoo_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        """Require a bare origin, and HTTPS unless the server is on this machine."""
        value = value.strip().rstrip("/")
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("ODOO_URL must look like https://yourcompany.odoo.com")
        if parts.username or parts.password or parts.path or parts.query or parts.fragment:
            raise ValueError("ODOO_URL must not contain credentials, a path or a query")
        if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS:
            raise ValueError("ODOO_URL must use https: the API key is sent with every request")
        return value


class McpSettings(OdooSettings):
    """The MCP server: the only process that holds the Odoo API key."""

    # Shared by the backend and the MCP server; generate with `openssl rand -hex 32`.
    mcp_service_token: SecretStr = Field(min_length=32)
    # Host headers the server answers to, comma-separated (DNS rebinding protection).
    mcp_allowed_hosts: str = "127.0.0.1:8100,localhost:8100"
    # Off: the server can only read. On: users can also confirm changes in the chat.
    odoo_allow_writes: bool = False
