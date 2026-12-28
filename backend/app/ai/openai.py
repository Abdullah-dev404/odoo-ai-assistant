"""OpenAI through the official SDK (Responses API, nothing stored by OpenAI)."""

import json
import logging
from collections.abc import AsyncGenerator, Sequence
from typing import Any

import openai

from app.ai.messages import AssistantMessage, Message, ToolCall, ToolMessage, ToolSpec, UserMessage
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

NAME = "openai"
MAX_TOKENS = 32_000


def _to_native(message: Message) -> list[dict[str, Any]]:
    if isinstance(message, UserMessage):
        text = "\n\n".join(t for t in (message.context, message.text) if t)
        return [{"role": "user", "content": text}]
    if isinstance(message, ToolMessage):
        return [
            {
                "type": "function_call_output",
                "call_id": r.call_id,
                "output": f"Error: {r.content}" if r.is_error else r.content,
            }
            for r in message.results
        ]
    if message.provider == NAME:
        return message.native
    items: list[dict[str, Any]] = []
    if message.text:
        items.append({"role": "assistant", "content": message.text})
    items += [
        {
            "type": "function_call",
            "call_id": c.id,
            "name": c.name,
            "arguments": json.dumps(c.arguments),
        }
        for c in message.tool_calls
    ]
    return items


class OpenAiProvider(StatelessProvider):
    def __init__(self, client: openai.AsyncOpenAI, model: str) -> None:
        self._client = client
        self._model = model

    async def close(self) -> None:
        await self._client.close()

    async def respond(
        self, *, system: str, tools: Sequence[ToolSpec], messages: Sequence[Message]
    ) -> AsyncGenerator[str | AssistantMessage]:
        request: dict[str, Any] = {
            "model": self._model,
            "instructions": system,
            "input": [item for message in messages for item in _to_native(message)],
            "tools": [
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.input_schema,
                    "strict": False,  # strict mode would make every optional filter required
                }
                for tool in tools
            ],
            "max_output_tokens": MAX_TOKENS,
            "store": False,
            "include": ["reasoning.encrypted_content"],
            "stream": True,
        }
        reply = None
        refused = False
        try:
            async for event in await self._client.responses.create(**request):
                if event.type == "response.output_text.delta":
                    yield event.delta
                elif event.type == "response.refusal.done":
                    refused = True
                elif event.type in (
                    "response.completed",
                    "response.incomplete",
                    "response.failed",
                ):
                    reply = event.response
        except openai.RateLimitError as exc:
            raise AiBusyError from _logged(exc)
        except openai.APIStatusError as exc:
            error = AiConfigurationError if exc.status_code < 500 else AiUnavailableError
            raise error from _logged(exc)
        except openai.APIConnectionError as exc:
            raise AiUnavailableError from exc
        except openai.APIError as exc:  # an error event in the middle of the stream
            raise AiError from exc

        if refused:
            raise AiRefusedError
        if reply is None:
            raise AiUnavailableError
        if reply.status == "incomplete":
            reason = reply.incomplete_details and reply.incomplete_details.reason
            logger.warning("openai: incomplete (%s)", reason)
            raise AiRefusedError if reason == "content_filter" else AiTooLongError
        if reply.status != "completed":
            logger.error("openai: status %s", reply.status)
            raise AiError
        try:
            calls = [
                ToolCall(id=item.call_id, name=item.name, arguments=json.loads(item.arguments))
                for item in reply.output
                if item.type == "function_call"
            ]
        except ValueError as exc:
            raise AiError from exc
        yield AssistantMessage(
            text=reply.output_text,
            tool_calls=calls,
            provider=NAME,
            native=[item.model_dump(mode="json", exclude_unset=True) for item in reply.output],
        )


def _logged(exc: openai.APIStatusError) -> openai.APIStatusError:
    """Log what is needed to fix the cause. A 401 text is left out: it can hold part of the key."""
    detail = "" if exc.status_code == 401 else exc.message[:300]
    logger.error("openai: HTTP %s, request %s: %s", exc.status_code, exc.request_id, detail)
    return exc
