"""FastAPI application entry point."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import Settings, get_settings
from app.services.odoo_client import OdooClient


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with OdooClient(settings) as client:
            app.state.odoo = client
            yield

    docs = settings.app_env == "development"
    app = FastAPI(
        title="Odoo AI Accounting Assistant",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Liveness only. It reveals nothing about Odoo because it needs no login."""
        return {"status": "ok"}

    return app
