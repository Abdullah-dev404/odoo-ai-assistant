"""Claude through the official Anthropic SDK."""

import logging
from collections.abc import AsyncGenerator, Sequence
from typing import Any

import anthropic

from app.ai.messages import AssistantMessage, Message, ToolCall, ToolSpec, UserMessage
from app.ai.messages import ToolMessage as ToolResults
from app.ai.provider import (
    AiBusyError,
    AiConfigurationError,
    AiError,
    AiRefusedError,
    AiTooLongError,
    AiUnavailableError,
    StatelessProvider,
)

logger = logging.getLogger(__name__)

NAME = "claude"
MAX_TOKENS = 32_000
BETAS = [
    # If a safety check declines a request, another Claude model may answer it instead.
    "server-side-fallback-2026-07-01",
    # Lets an old chat continue after an app update changed the instructions or the tools.
    "thinking-binding-controls-2026-08-01",
]


def _to_native(message: Message) -> dict[str, Any]:
    if isinstance(message, UserMessage):
        blocks = [{"type": "text", "text": t} for t in (message.context, message.text) if t]
        return {"role": "user", "content": blocks}
    if isinstance(message, ToolResults):
        results = [
            {
                "type": "tool_result",
                "tool_use_id": r.call_id,
                "content": r.content,
                "is_error": r.is_error,
            }
            for r in message.results
        ]
        return {"role": "user", "content": results}
    if message.provider == NAME:
        return {"role": "assistant", "content": message.native}
    content: list[dict[str, Any]] = [{"type": "text", "text": message.text}] if message.text else []
    content += [
        {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
        for c in message.tool_calls
    ]
    return {"role": "assistant", "content": content}


class ClaudeProvider(StatelessProvider):
    def __init__(self, client: anthropic.AsyncAnthropic, model: str, effort: str) -> None:
        self._client = client
        self._model = model
        self._effort = effort

    async def close(self) -> None:
        await self._client.close()

    async def respond(
        self, *, system: str, tools: Sequence[ToolSpec], messages: Sequence[Message]
    ) -> AsyncGenerator[str | AssistantMessage]:
        request: dict[str, Any] = {
            "model": self._model,
            "max_tokens": MAX_TOKENS,
            "system": system,
            "tools": [tool.model_dump() for tool in tools],
            "messages": [_to_native(message) for message in messages],
            "thinking": {
                "type": "adaptive",
                "block_binding": {"prefix_mismatch_behavior": "drop_block"},
            },
            "output_config": {"effort": self._effort},
            "cache_control": {"type": "ephemeral"},
            "fallbacks": "default",
            "betas": BETAS,
        }
        try:
            async with self._client.beta.messages.stream(**request) as stream:
                async for event in stream:
                    if event.type == "text":
                        yield event.text
                reply = await stream.get_final_message()
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            raise AiConfigurationError from _logged(exc)
        except (anthropic.BadRequestError, anthropic.NotFoundError) as exc:
            raise AiConfigurationError from _logged(exc)
        except anthropic.RateLimitError as exc:
            raise AiBusyError from _logged(exc)
        except anthropic.APIStatusError as exc:
            busy = exc.status_code == 529 or exc.type == "overloaded_error"
            raise (AiBusyError if busy else AiUnavailableError) from _logged(exc)
        except anthropic.APIConnectionError as exc:
            raise AiUnavailableError from exc

        usage = reply.usage
        logger.info(
            "claude: stop=%s in=%s cached=%s out=%s",
            reply.stop_reason,
            usage.input_tokens,
            usage.cache_read_input_tokens,
            usage.output_tokens,
        )
        if reply.stop_reason == "refusal":
            raise AiRefusedError
        if reply.stop_reason in ("max_tokens", "model_context_window_exceeded"):
            raise AiTooLongError  # tool arguments may be cut off, so nothing may run
        calls = [
            ToolCall(id=block.id, name=block.name, arguments=dict(block.input))
            for block in reply.content
            if block.type == "tool_use"
        ]
        if reply.stop_reason != ("tool_use" if calls else "end_turn"):
            logger.error("claude: unexpected stop reason %s", reply.stop_reason)
            raise AiError
        yield AssistantMessage(
            text="".join(block.text for block in reply.content if block.type == "text"),
            tool_calls=calls,
            provider=NAME,
            native=[
                block.model_dump(mode="json", by_alias=True, exclude_unset=True)
                for block in reply.content
            ],
        )


def _logged(exc: anthropic.APIStatusError) -> anthropic.APIStatusError:
    """Log what is needed to fix the cause. A 401 text is left out: it can hold part of the key."""
    detail = "" if exc.status_code == 401 else exc.message[:300]
    logger.error("claude: HTTP %s, request %s: %s", exc.status_code, exc.request_id, detail)
    return exc
