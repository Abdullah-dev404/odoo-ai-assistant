"""One chat turn: the AI asks for tools, the MCP server runs them, until there is an answer."""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Callable, Collection, Iterator, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Any, Literal

import httpx2
from mcp import MCPError
from mcp.client import Client
from pydantic import BaseModel

from app.ai.figures import unsupported_figures
from app.ai.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolMessage,
    ToolOutcome,
    ToolSpec,
    UserMessage,
)
from app.ai.prompt import SYSTEM_PROMPT
from app.ai.provider import AiError, AiProvider, AiSession
from app.schemas.operations import PreparedOperation

logger = logging.getLogger(__name__)

MAX_ROUNDS = 12
MAX_CALLS_PER_ROUND = 10
CONTEXT_TOOL = "get_accounting_context"


class TextEvent(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ToolStartedEvent(BaseModel):
    type: Literal["tool_started"] = "tool_started"
    id: str
    name: str
    title: str


class ToolFinishedEvent(BaseModel):
    type: Literal["tool_finished"] = "tool_finished"
    id: str
    name: str
    is_error: bool
    data: Any  # the tool's own result, so the interface can draw exact tables from it


class AnswerEvent(BaseModel):
    """The turn is complete. `messages` is everything to add to the history."""

    type: Literal["answer"] = "answer"
    messages: list[Message]
    unsupported_figures: list[str]
    proposals: list[PreparedOperation] = []


Event = TextEvent | ToolStartedEvent | ToolFinishedEvent | AnswerEvent
Connect = Callable[[], AbstractAsyncContextManager[Client]]


class ToolsUnavailableError(AiError):
    code = "tools_unavailable"
    user_message = "The accounting service is not running or cannot be reached."


class OdooUnavailableError(AiError):
    code = "odoo_unavailable"

    def __init__(self, user_message: str) -> None:
        super().__init__(user_message)
        self.user_message = user_message


class TooManyStepsError(AiError):
    code = "too_many_steps"
    user_message = "This question needed too many lookups. Try a narrower question."


class ChatEngine:
    def __init__(self, provider: AiProvider, connect: Connect) -> None:
        self._provider = provider
        self._connect = connect

    async def ask(
        self,
        history: Sequence[Message],
        question: str,
        changes: Sequence[Any] = (),
        allowed_changes: Collection[str] = (),
    ) -> AsyncGenerator[Event]:
        """Answer one question. Raises AiError; a failed turn leaves nothing to save.

        `changes` tells the AI what became of the changes proposed earlier in the conversation.
        `allowed_changes` names the changes that this user may prepare.
        """
        try:
            async with self._connect() as client, self._provider.session() as ai:
                async for event in self._turn(
                    client, ai, history, question, changes, allowed_changes
                ):
                    yield event
        except AiError:
            raise
        except Exception as exc:
            # The MCP client wraps connection failures in exception groups of its own.
            errors = list(_flatten(exc))
            for error in errors:
                if isinstance(error, AiError):
                    raise error from exc
            logger.exception("Chat turn failed")
            offline = any(isinstance(e, httpx2.HTTPError | MCPError) for e in errors)
            raise (ToolsUnavailableError if offline else AiError) from exc

    async def _turn(
        self,
        client: Client,
        ai: AiSession,
        history: Sequence[Message],
        question: str,
        changes: Sequence[Any],
        allowed_changes: Collection[str],
    ) -> AsyncGenerator[Event]:
        # Only tools marked read-only are offered, and only offered tools are ever run.
        listed = [
            tool
            for tool in (await client.list_tools()).tools
            if tool.annotations
            and tool.annotations.read_only_hint
            and tool.name != CONTEXT_TOOL
            and (not (tool.meta or {}).get("proposal") or tool.name in allowed_changes)
        ]
        proposing = {tool.name for tool in listed if (tool.meta or {}).get("proposal")}
        proposals: list[PreparedOperation] = []
        titles = {tool.name: tool.title or tool.name for tool in listed}
        specs = [
            ToolSpec(
                name=tool.name,
                description=tool.description or "",
                input_schema=dict(tool.input_schema),
            )
            for tool in sorted(listed, key=lambda tool: tool.name)
        ]
        new: list[Message] = [
            UserMessage(text=question, context=await self._context(client, changes))
        ]

        for _ in range(MAX_ROUNDS):
            reply: AssistantMessage | None = None
            async for part in ai.respond(
                system=SYSTEM_PROMPT, tools=specs, messages=[*history, *new]
            ):
                if isinstance(part, str):
                    yield TextEvent(text=part)
                else:
                    reply = part
            if reply is None:
                raise AiError
            new.append(reply)
            if not reply.tool_calls:
                reply.unsupported_figures = unsupported_figures(reply.text, _sources(history, new))
                yield AnswerEvent(
                    messages=new,
                    unsupported_figures=reply.unsupported_figures,
                    proposals=proposals,
                )
                return
            for call in reply.tool_calls:
                yield ToolStartedEvent(
                    id=call.id, name=call.name, title=titles.get(call.name, call.name)
                )
            outcomes = await asyncio.gather(
                *(
                    self._run(client, call, allowed=call.name in titles and n < MAX_CALLS_PER_ROUND)
                    for n, call in enumerate(reply.tool_calls)
                )
            )
            for outcome in outcomes:
                if outcome.name in proposing and not outcome.is_error:
                    # The seal is what makes a proposal executable: it never reaches the AI.
                    prepared = PreparedOperation.model_validate_json(outcome.content)
                    proposals.append(prepared)
                    outcome.content = prepared.model_dump_json(exclude={"seal"})
                yield ToolFinishedEvent(
                    id=outcome.call_id,
                    name=outcome.name,
                    is_error=outcome.is_error,
                    data=outcome.content if outcome.is_error else json.loads(outcome.content),
                )
            new.append(ToolMessage(results=list(outcomes)))
        raise TooManyStepsError

    @staticmethod
    async def _context(client: Client, changes: Sequence[Any]) -> str:
        result = await client.call_tool(CONTEXT_TOOL, {})
        if result.is_error:
            raise OdooUnavailableError(_error_text(result.content))
        facts = json.dumps(result.structured_content, ensure_ascii=False)
        context = f"<context>\n{facts}\n</context>"
        if changes:
            states = json.dumps(changes, ensure_ascii=False)
            context += f"\n<proposed_changes>\n{states}\n</proposed_changes>"
        return context

    @staticmethod
    async def _run(client: Client, call: ToolCall, *, allowed: bool) -> ToolOutcome:
        if not allowed:
            logger.warning("Refused tool call: %s", call.name[:64])
            return ToolOutcome(
                call_id=call.id,
                name=call.name,
                content="Not run: this tool does not exist, or too many calls at once.",
                is_error=True,
            )
        result = await client.call_tool(call.name, call.arguments)
        logger.info("Tool %s: %s", call.name, "error" if result.is_error else "ok")
        return ToolOutcome(
            call_id=call.id,
            name=call.name,
            content=_error_text(result.content)
            if result.is_error
            else json.dumps(result.structured_content, ensure_ascii=False),
            is_error=bool(result.is_error),
        )


def _error_text(content: Sequence[Any]) -> str:
    text = " ".join(getattr(block, "text", "") for block in content).strip()
    return text or "The tool failed."


def _sources(*groups: Sequence[Message]) -> list[str]:
    """Everything a figure may legitimately come from. The AI's own words do not count."""
    texts: list[str] = []
    for group in groups:
        for message in group:
            if isinstance(message, UserMessage):
                texts += [message.text, message.context]
            elif isinstance(message, ToolMessage):
                texts += [result.content for result in message.results if not result.is_error]
    return texts


def _flatten(exc: BaseException) -> Iterator[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            yield from _flatten(inner)
    else:
        yield exc
