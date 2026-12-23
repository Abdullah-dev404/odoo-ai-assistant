import pytest
from pydantic import ValidationError

from app.config import AiSettings
from tests.conftest import SECRET, make_settings


def test_secret_is_never_printed() -> None:
    settings = make_settings()
    assert SECRET not in repr(settings)
    assert SECRET not in settings.model_dump_json()


def test_url_is_normalised() -> None:
    assert make_settings(odoo_url="https://x.odoo.com/ ").odoo_url == "https://x.odoo.com"


@pytest.mark.parametrize(
    "url",
    [
        "http://x.odoo.com",
        "x.odoo.com",
        "ftp://x.odoo.com",
        "https://user:pw@x.odoo.com",
        "https://x.odoo.com/odoo/accounting",
        "https://x.odoo.com?db=1",
    ],
)
def test_unsafe_urls_are_rejected(url: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(odoo_url=url)


def test_plain_http_is_allowed_only_locally() -> None:
    assert make_settings(odoo_url="http://localhost:8069").odoo_url == "http://localhost:8069"


def test_blank_expiry_means_unknown() -> None:
    assert make_settings(odoo_api_key_expires_on="").odoo_api_key_expires_on is None


def test_empty_key_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(odoo_api_key="")


def test_validation_error_does_not_echo_the_secret() -> None:
    with pytest.raises(ValidationError) as caught:
        make_settings(app_env="production", log_level="DEBUG")
    assert SECRET not in str(caught.value)


def test_the_chosen_ai_provider_must_be_configured() -> None:
    token = {"mcp_service_token": "t" * 32}
    with pytest.raises(ValidationError, match="ANTHROPIC_API_KEY"):
        AiSettings(_env_file=None, **token)
    with pytest.raises(ValidationError, match="OPENAI_MODEL"):
        AiSettings(_env_file=None, ai_provider="openai", openai_api_key="k", **token)
    assert AiSettings(_env_file=None, anthropic_api_key="k", **token).ai_provider == "claude"
