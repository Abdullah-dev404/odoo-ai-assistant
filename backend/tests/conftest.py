import pytest

from app.config import Settings

SECRET = "test-secret-key-value"


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "odoo_url": "https://odoo.test",
        "odoo_database": "testdb",
        "odoo_api_key": SECRET,
    }
    return Settings(_env_file=None, **(values | overrides))  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests must not pick up a developer's real configuration."""
    for name in ("ODOO_URL", "ODOO_DATABASE", "ODOO_API_KEY", "APP_ENV", "LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)
