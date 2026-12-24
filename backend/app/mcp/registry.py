"""MCP server with the guarantees every accounting tool needs."""

import functools
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, InputRequiredResult, Tool, ToolAnnotations

from app.services.errors import OdooError


class AccountingMCPServer(MCPServer[Any]):
    """Rejects arguments a tool does not declare.

    The SDK drops them silently, so a filter invented by the AI would be ignored and an
    unfiltered total would look like the answer to the filtered question.
    """

    async def list_tools(self) -> list[Tool]:
        tools = await super().list_tools()
        return [
            tool.model_copy(
                update={"input_schema": {**tool.input_schema, "additionalProperties": False}}
            )
            for tool in tools
        ]

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        schemas: Mapping[str, Mapping[str, Any]] = {
            tool.name: tool.input_schema for tool in await super().list_tools()
        }
        if name in schemas:
            unknown = sorted(set(arguments) - set(schemas[name].get("properties", {})))
            if unknown:
                raise ToolError(f"Unknown argument(s) for {name}: {', '.join(unknown)}")
        return await super().call_tool(name, arguments, context)


# Marks tools whose result is a sealed proposal. Preparing one changes nothing in Odoo.
PROPOSAL_META = {"proposal": True}


def _add[**P, R](
    server: MCPServer[Any],
    title: str,
    function: Callable[P, Awaitable[R]],
    *,
    read_only: bool,
    meta: dict[str, Any] | None = None,
) -> None:
    @functools.wraps(function)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await function(*args, **kwargs)
        except OdooError as exc:
            # The user-safe message only; any other exception is masked by the SDK.
            raise ToolError(f"[{exc.code}] {exc.user_message}") from exc

    server.tool(
        title=title,
        annotations=ToolAnnotations(
            read_only_hint=read_only,
            destructive_hint=not read_only,
            idempotent_hint=read_only,
            open_world_hint=False,
        ),
        meta=meta,
    )(wrapper)


def add_read_tool[**P, R](
    server: MCPServer[Any], title: str, function: Callable[P, Awaitable[R]]
) -> None:
    """Register a tool that never changes Odoo. Its docstring is what the AI reads."""
    _add(server, title, function, read_only=True)


def add_proposal_tool[**P, R](
    server: MCPServer[Any], title: str, function: Callable[P, Awaitable[R]]
) -> None:
    """Register a tool that prepares a change for the user to confirm."""
    _add(server, title, function, read_only=True, meta=PROPOSAL_META)


def add_write_tool[**P, R](
    server: MCPServer[Any], title: str, function: Callable[P, Awaitable[R]]
) -> None:
    """Register a tool that changes Odoo. The chat never offers these to the AI."""
    _add(server, title, function, read_only=False)
