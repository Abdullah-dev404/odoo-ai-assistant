"""MCP server entry point:

uvicorn --factory app.mcp.server:create_mcp_app --port 8100
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.types import ASGIApp

from app.config import McpSettings
from app.mcp.registry import AccountingMCPServer
from app.mcp.tools import accounting, invoices, journals, payments, reconciliation
from app.security.service_token import ServiceTokenMiddleware
from app.services.odoo_client import OdooClient


def build_server(odoo: OdooClient) -> MCPServer[Any]:
    server = AccountingMCPServer("odoo-accounting", title="Odoo Accounting")
    for tools in (accounting, invoices, payments, journals, reconciliation):
        tools.register(server, odoo)
    return server


def create_mcp_app(settings: McpSettings | None = None) -> ASGIApp:
    settings = settings or McpSettings()
    logging.basicConfig(level=settings.log_level)
    odoo = OdooClient(settings)
    app = build_server(odoo).streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[h.strip() for h in settings.mcp_allowed_hosts.split(",") if h.strip()]
        ),
    )

    sdk_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(starlette: Starlette) -> AsyncIterator[Any]:
        async with odoo, sdk_lifespan(starlette) as state:
            yield state

    app.router.lifespan_context = lifespan
    return ServiceTokenMiddleware(app, settings.mcp_service_token)
