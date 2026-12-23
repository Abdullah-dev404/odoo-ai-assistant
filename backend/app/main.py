"""Web backend entry point. It holds no Odoo credentials; only the MCP server does."""

import logging

from fastapi import FastAPI

from app.config import AppSettings


def create_app(settings: AppSettings | None = None) -> FastAPI:
    settings = settings or AppSettings()
    logging.basicConfig(level=settings.log_level)

    docs = settings.app_env == "development"
    app = FastAPI(
        title="Odoo AI Accounting Assistant",
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Liveness only. It reveals nothing about Odoo because it needs no login."""
        return {"status": "ok"}

    return app
