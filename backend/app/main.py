"""Web backend entry point. It holds no Odoo credentials; only the MCP server does.

uvicorn --factory app.main:create_app --port 8000
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.ai.factory import create_provider
from app.ai.provider import AiProvider
from app.api import auth, chat, operations
from app.api.dependencies import Services
from app.chat.engine import ChatEngine, Connect
from app.chat.history import ChatHistory
from app.chat.operations import OperationDesk
from app.config import WebSettings
from app.db.session import Database
from app.mcp.client import connect as connect_mcp
from app.security.auth import AuthService


def create_app(
    settings: WebSettings | None = None,
    provider: AiProvider | None = None,
    connect: Connect | None = None,
) -> FastAPI:
    settings = settings or WebSettings()
    logging.basicConfig(level=settings.log_level)
    ai = provider or create_provider(settings)
    database = Database(settings)
    open_mcp = connect or (lambda: connect_mcp(settings))
    desk = OperationDesk(database, open_mcp)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await database.create_tables()
        await desk.recover()
        yield
        await desk.finish_running()
        await ai.close()
        await database.close()

    docs = settings.app_env == "development"
    app = FastAPI(
        title="Odoo AI Accounting Assistant",
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.services = Services(
        auth=AuthService(database, settings.session_hours),
        history=ChatHistory(database),
        engine=ChatEngine(ai, open_mcp),
        operations=desk,
    )
    app.include_router(auth.router)
    app.include_router(chat.router)
    app.include_router(operations.router)

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Liveness only. It reveals nothing about Odoo because it needs no login."""
        return {"status": "ok"}

    return app
