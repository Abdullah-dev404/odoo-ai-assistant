from fastapi.testclient import TestClient

from app.config import AppSettings
from app.main import create_app


def test_health_reveals_nothing() -> None:
    with TestClient(create_app(AppSettings(_env_file=None))) as client:
        assert client.get("/health").json() == {"status": "ok"}


def test_api_docs_are_disabled_in_production() -> None:
    with TestClient(create_app(AppSettings(_env_file=None, app_env="production"))) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
