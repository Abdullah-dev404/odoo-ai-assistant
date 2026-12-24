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
from app.mcp.tools import (
    accounting,
    invoices,
    journals,
    lookups,
    operations,
    payments,
    reconciliation,
)
from app.security.service_token import ServiceTokenMiddleware
from app.services.odoo_client import OdooClient
from app.services.odoo_policy import DEFAULT_POLICY, WRITE_POLICY
from app.services.operations.service import OperationService


def build_server(odoo: OdooClient, changes: OperationService | None = None) -> MCPServer[Any]:
    """Without `changes`, the server has no tool that prepares or makes a change."""
    server = AccountingMCPServer("odoo-accounting", title="Odoo Accounting")
    for tools in (accounting, invoices, payments, journals, reconciliation, lookups):
        tools.register(server, odoo)
    if changes:
        operations.register(server, changes)
    return server


def create_mcp_app(settings: McpSettings | None = None) -> ASGIApp:
    settings = settings or McpSettings()
    logging.basicConfig(level=settings.log_level)
    allow = settings.odoo_allow_writes
    odoo = OdooClient(settings, policy=WRITE_POLICY if allow else DEFAULT_POLICY)
    changes = OperationService(odoo, settings.mcp_service_token) if allow else None
    app = build_server(odoo, changes).streamable_http_app(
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
