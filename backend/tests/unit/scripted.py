"""A stand-in for the AI that plays fixed replies, for tests of everything around it."""

from collections.abc import AsyncGenerator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

from mcp.client import Client

from app.ai.messages import AssistantMessage, Message, ToolCall, ToolSpec
from app.ai.provider import AiError, StatelessProvider
from app.chat.engine import Connect
from app.mcp.server import build_server
from app.services.odoo_client import OdooClient
from app.services.operations.service import OperationService

Step = str | AiError | list[tuple[str, dict[str, Any]]]


class ScriptedProvider(StatelessProvider):
    """Each step is an answer, an error, or a list of (tool, arguments) to call."""

    def __init__(self, *steps: Step) -> None:
        self.steps = list(steps)
        self.requests: list[list[Message]] = []
        self.tools: list[str] = []

    async def respond(
        self, *, system: str, tools: Sequence[ToolSpec], messages: Sequence[Message]
    ) -> AsyncGenerator[str | AssistantMessage]:
        self.requests.append(list(messages))
        self.tools = [tool.name for tool in tools]
        step = self.steps.pop(0)
        if isinstance(step, AiError):
            raise step
        if isinstance(step, str):
            yield step
            yield AssistantMessage(text=step, provider="scripted")
            return
        calls = [
            ToolCall(id=f"call{len(self.requests)}-{n}", name=name, arguments=arguments)
            for n, (name, arguments) in enumerate(step)
        ]
        yield AssistantMessage(text="", tool_calls=calls, provider="scripted")

    async def close(self) -> None:
        pass


def connect_to(odoo: OdooClient, changes: OperationService | None = None) -> Connect:
    def connect() -> AbstractAsyncContextManager[Client]:
        @asynccontextmanager
        async def session() -> AsyncGenerator[Client]:
            async with Client(build_server(odoo, changes)) as client:
                yield client

        return session()

    return connect
