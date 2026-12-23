"""Authenticated client for our own MCP server."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from app.config import McpClientSettings


@asynccontextmanager
async def connect(settings: McpClientSettings) -> AsyncIterator[Client]:
    token = settings.mcp_service_token.get_secret_value()
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=120) as http,
        Client(streamable_http_client(settings.mcp_url, http_client=http)) as client,
    ):
        yield client
