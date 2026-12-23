"""Environment-based configuration. Secrets are SecretStr so they never appear in logs."""

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BeforeValidator, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
REPO_ROOT = Path(__file__).resolve().parents[2]


def _blank_to_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


class Settings(BaseSettings):
    # hide_input_in_errors: a validation error must not echo a secret.
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", extra="ignore", hide_input_in_errors=True
    )

    app_env: Literal["development", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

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

    @model_validator(mode="after")
    def _production_rules(self) -> "Settings":
        if self.app_env == "production" and self.log_level == "DEBUG":
            raise ValueError("LOG_LEVEL=DEBUG is not allowed in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
