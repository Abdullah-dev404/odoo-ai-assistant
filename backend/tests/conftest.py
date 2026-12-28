import pytest

from app.config import OdooSettings

SECRET = "test-secret-key-value"


def make_settings(**overrides: object) -> OdooSettings:
    values: dict[str, object] = {
        "odoo_url": "https://odoo.test",
        "odoo_database": "testdb",
        "odoo_api_key": SECRET,
    }
    return OdooSettings(_env_file=None, **(values | overrides))  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests must not pick up a developer's real configuration."""
    for name in (
        "ODOO_URL",
        "ODOO_DATABASE",
        "ODOO_API_KEY",
        "ODOO_ALLOW_WRITES",
        "APP_ENV",
        "LOG_LEVEL",
        "MCP_SERVICE_TOKEN",
        "AI_PROVIDER",
        "CLAUDE_PRO_MODEL",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "OPENAI_MODEL",
        "DATABASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)
