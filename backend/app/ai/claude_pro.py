"""Claude through your own Pro or Max plan, by way of the official Claude Agent SDK.

For one person on their own computer: Anthropic allows a plan to be used only by its owner.
The configuration refuses it in production; use the API key there.

The SDK runs Claude Code, which asks for tools and expects them to be run. Here it gets no tools
of its own (no files, no commands, no web). It sees only the Odoo tools that the chat engine
offers, and each request for one is handed back to the engine, so roles, confirmations and the
figure check work exactly as with an API key.
"""

import asyncio
import json
import logging
import os
import shutil
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Literal

import claude_agent_sdk as sdk
from mcp import types
from mcp.server import Server

from app.ai.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolMessage,
    ToolOutcome,
    ToolSpec,
    UserMessage,
)
from app.ai.provider import (
    AiBusyError,
    AiConfigurationError,
    AiError,
    AiRefusedError,
    AiSession,
    AiTooLongError,
    AiUnavailableError,
)

logger = logging.getLogger(__name__)

NAME = "claude_pro"
SERVER = "odoo"
PREFIX = f"mcp__{SERVER}__"
CALL_ID = "claudecode/toolUseId"
MAX_RESULT_CHARS = 500_000

Effort = Literal["low", "medium", "high", "xhigh", "max"]

_FIXED_ENV = {
    "ENABLE_TOOL_SEARCH": "false",  # offer all tools at once
    "MAX_MCP_OUTPUT_TOKENS": "200000",  # reports must arrive whole, never cut or saved to a file
    "DISABLE_COMPACT": "1",  # an error is better than figures replaced by a summary
    "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1",
    "CLAUDE_CODE_MAX_RETRIES": "2",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
}
_OWN_SECRETS = ("ODOO_API_KEY", "MCP_SERVICE_TOKEN", "OPENAI_API_KEY", "DATABASE_URL")


class PlanLoginError(AiConfigurationError):
    user_message = (
        "Claude is not logged in with your plan on this computer. Run: python -m app.claude_login"
    )


class PlanNotUsedError(AiConfigurationError):
    user_message = (
        "Claude would use an API key instead of your plan, so nothing was asked. Remove API keys "
        "from the Claude Code settings, or set AI_PROVIDER=claude."
    )


class PlanLimitError(AiBusyError):
    user_message = (
        "The usage limit of your Claude plan is reached. Try again when it resets, "
        "or use an API key."
    )


def clean_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """Blank what would make Claude Code bill an API key, and secrets it has no use for."""
    paid = ("ANTHROPIC_", "CLAUDE_CODE_USE_")
    blank = [name for name in environ if name.startswith(paid) or name in _OWN_SECRETS]
    return dict.fromkeys(blank, "")


def _escape(value: Any) -> str:
    """JSON that cannot close the tag around it, whatever a record in Odoo is called."""
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c")


def to_prompt(messages: Sequence[Message]) -> str:
    """The question, preceded by the earlier conversation, which Claude Code does not keep."""
    *earlier, question = messages
    if not isinstance(question, UserMessage):
        raise TypeError("A conversation turn starts with a question")
    lines = []
    for message in earlier:
        if isinstance(message, UserMessage):
            lines.append(_escape({"user": message.text}))
        elif isinstance(message, ToolMessage):
            lines += [
                _escape({"tool": r.name, "error" if r.is_error else "result": r.content})
                for r in message.results
            ]
        else:
            if message.text:
                lines.append(_escape({"you": message.text}))
            lines += [
                _escape({"you_called": c.name, "arguments": c.arguments})
                for c in message.tool_calls
            ]
    parts = []
    if lines:
        text = "\n".join(lines)
        parts.append(f"<earlier_conversation>\n{text}\n</earlier_conversation>")
    return "\n\n".join([*parts, *(t for t in (question.context, question.text) if t)])


class _PlanSession:
    """One question: Claude Code keeps running while the engine runs the tools it asked for."""

    def __init__(self, options: sdk.ClaudeAgentOptions) -> None:
        self._options = options
        self._client: sdk.ClaudeSDKClient | None = None
        self._messages: AsyncIterator[Any] | None = None
        self._outcomes: dict[str, asyncio.Future[ToolOutcome]] = {}
        self._waiting = False

    async def respond(
        self, *, system: str, tools: Sequence[ToolSpec], messages: Sequence[Message]
    ) -> AsyncGenerator[str | AssistantMessage]:
        self._waiting = False
        try:
            if self._messages is None:
                self._messages = await self._start(system, tools, to_prompt(messages))
            elif isinstance(messages[-1], ToolMessage):
                for outcome in messages[-1].results:
                    self._outcome(outcome.call_id).set_result(outcome)
            async for part in self._read(self._messages):
                yield part
        except sdk.CLINotFoundError as exc:
            raise AiConfigurationError from exc
        except sdk.ClaudeSDKError as exc:
            logger.error("claude_pro: %s", type(exc).__name__)
            raise AiUnavailableError from exc

    async def close(self) -> None:
        if not self._client:
            return
        if self._waiting:  # stopped while tools were wanted: Claude Code would wait for them
            with suppress(sdk.ClaudeSDKError, TimeoutError):
                async with asyncio.timeout(2):
                    await self._client.interrupt()
        await self._client.disconnect()

    async def _start(self, system: str, tools: Sequence[ToolSpec], prompt: str) -> Any:
        options = self._options
        options.system_prompt = system
        options.mcp_servers = {
            SERVER: {"type": "sdk", "name": SERVER, "instance": self._server(tools)}
        }
        options.allowed_tools = [PREFIX + tool.name for tool in tools]
        self._client = sdk.ClaudeSDKClient(options)
        await self._client.connect()
        account = (await self._client.get_server_info() or {}).get("account") or {}
        if account.get("apiKeySource", "none") != "none" or (
            account.get("apiProvider", "firstParty") != "firstParty"
        ):
            raise PlanNotUsedError
        await self._client.query(prompt)
        return self._client.receive_messages()

    def _outcome(self, call_id: str) -> asyncio.Future[ToolOutcome]:
        return self._outcomes.setdefault(call_id, asyncio.get_running_loop().create_future())

    def _server(self, tools: Sequence[ToolSpec]) -> Server[Any]:
        """Runs nothing: every call waits for the result that the chat engine hands over."""
        listed = [
            types.Tool(
                name=tool.name,
                description=tool.description,
                input_schema=tool.input_schema,
                annotations=types.ToolAnnotations(read_only_hint=True),
                _meta={"anthropic/maxResultSizeChars": MAX_RESULT_CHARS},
            )
            for tool in tools
        ]

        async def list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
            return types.ListToolsResult(tools=listed)

        async def call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
            call_id = (params.meta or {}).get(CALL_ID)
            if not isinstance(call_id, str):
                raise RuntimeError("Claude Code did not say which call this is")
            outcome = await self._outcome(call_id)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=outcome.content)],
                is_error=outcome.is_error,
            )

        return Server(SERVER, on_list_tools=list_tools, on_call_tool=call_tool)

    async def _read(self, messages: AsyncIterator[Any]) -> AsyncGenerator[str | AssistantMessage]:
        """Up to the point where tools are wanted or the answer is complete."""
        text = ""
        calls: list[ToolCall] = []
        stop: str | None = None
        async for message in messages:
            if isinstance(message, sdk.StreamEvent):
                event = message.event
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta":
                    text += delta["text"]
                    yield delta["text"]
                elif event["type"] == "message_delta":
                    stop = delta.get("stop_reason")
                    if stop == "refusal":
                        raise AiRefusedError  # Claude Code would ask again
                elif event["type"] == "message_stop" and stop == "tool_use" and calls:
                    self._waiting = True
                    yield AssistantMessage(text=text, tool_calls=calls, provider=NAME)
                    return
            elif isinstance(message, sdk.AssistantMessage):
                if message.error:
                    raise _error(message.error, None, "")
                calls += [
                    ToolCall(id=b.id, name=b.name.removeprefix(PREFIX), arguments=dict(b.input))
                    for b in message.content
                    if isinstance(b, sdk.ToolUseBlock)
                ]
            elif isinstance(message, sdk.ResultMessage):
                reason = message.stop_reason or stop
                logger.info("claude_pro: stop=%s turns=%s", reason, message.num_turns)
                if message.is_error or message.subtype != "success":
                    raise _error(None, message.api_error_status, message.result or "")
                if reason in ("max_tokens", "model_context_window_exceeded"):
                    raise AiTooLongError
                yield AssistantMessage(text=text, provider=NAME)
                return
        raise AiUnavailableError  # Claude Code ended without an answer


def _error(kind: str | None, status: int | None, text: str) -> AiError:
    logger.error("claude_pro: error=%s HTTP %s", kind, status)
    if kind == "authentication_failed" or status in (401, 403):
        return PlanLoginError()
    if kind in ("rate_limit", "billing_error") or status == 429:
        return PlanLimitError()
    if status == 529:
        return AiBusyError()
    if "too long" in text.lower() or status == 413:
        return AiTooLongError()
    if kind == "invalid_request" or status in (400, 404):
        return AiConfigurationError()
    return AiUnavailableError()


class ClaudePlanProvider:
    def __init__(
        self, model: str | None, effort: Effort, extra_env: Mapping[str, str] | None = None
    ) -> None:
        self._model = model
        self._effort = effort
        self._extra_env = dict(extra_env or {})
        # An empty folder, so that Claude Code finds no project instructions or settings.
        self._folder = Path(tempfile.mkdtemp(prefix="odoo-assistant-"))

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[AiSession]:
        session = _PlanSession(
            sdk.ClaudeAgentOptions(
                tools=[],
                permission_mode="dontAsk",
                setting_sources=[],
                strict_mcp_config=True,
                verbatim_prompts=True,
                include_partial_messages=True,
                extra_args={"no-session-persistence": None},
                model=self._model,
                effort=self._effort,
                cwd=self._folder,
                max_buffer_size=16 * 1024 * 1024,
                env=clean_environment(os.environ) | _FIXED_ENV | self._extra_env,
            )
        )
        try:
            yield session
        finally:
            await session.close()

    async def close(self) -> None:
        shutil.rmtree(self._folder, ignore_errors=True)
