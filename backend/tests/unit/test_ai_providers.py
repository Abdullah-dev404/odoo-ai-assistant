"""The adapters against recorded-style HTTP streams: what is sent, and how replies are read."""

import json
from collections.abc import Callable, Sequence
from typing import Any

import anthropic
import httpx2
import openai
import pytest

from app.ai.claude import ClaudeProvider
from app.ai.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolMessage,
    ToolOutcome,
    ToolSpec,
    UserMessage,
)
from app.ai.openai import OpenAiProvider
from app.ai.provider import (
    AiBusyError,
    AiConfigurationError,
    AiProvider,
    AiRefusedError,
    AiTooLongError,
    AiUnavailableError,
)

KEY = "sk-secret-test-key"
TOOL = ToolSpec(name="get_cash", description="Cash", input_schema={"type": "object"})
QUESTION = UserMessage(text="How much cash?", context="<context>today</context>")

Handler = Callable[[httpx2.Request], httpx2.Response]


def claude(handler: Handler) -> AiProvider:
    http = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))
    client = anthropic.AsyncAnthropic(api_key=KEY, http_client=http, max_retries=0)
    return ClaudeProvider(client, "claude-test", "medium")


def gpt(handler: Handler) -> AiProvider:
    http = openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))
    return OpenAiProvider(
        openai.AsyncOpenAI(api_key=KEY, http_client=http, max_retries=0), "gpt-test"
    )


def sse(events: Sequence[dict[str, Any]]) -> httpx2.Response:
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=body)


def claude_stream(blocks: Sequence[dict[str, Any]], stop: str) -> httpx2.Response:
    usage = {"input_tokens": 1, "output_tokens": 1}
    start = {"id": "m", "type": "message", "role": "assistant", "model": "x", "content": []}
    start |= {"stop_reason": None, "stop_sequence": None, "usage": usage}
    events: list[dict[str, Any]] = [{"type": "message_start", "message": start}]
    for n, block in enumerate(blocks):
        empty: dict[str, Any] = dict(block)
        if block["type"] == "text":
            empty["text"], delta = "", {"type": "text_delta", "text": block["text"]}
        elif block["type"] == "thinking":
            empty["signature"], delta = "", {"type": "signature_delta"}
            delta["signature"] = block["signature"]
        else:
            empty["input"], delta = {}, {"type": "input_json_delta"}
            delta["partial_json"] = json.dumps(block["input"])
        events += [
            {"type": "content_block_start", "index": n, "content_block": empty},
            {"type": "content_block_delta", "index": n, "delta": delta},
            {"type": "content_block_stop", "index": n},
        ]
    delta = {"stop_reason": stop, "stop_sequence": None}
    events.append({"type": "message_delta", "delta": delta, "usage": usage})
    events.append({"type": "message_stop"})
    return sse(events)


def openai_stream(output: list[dict[str, Any]], status: str = "completed", **extra: Any) -> Any:
    response = {"id": "r", "object": "response", "created_at": 1, "model": "x", "status": status}
    response |= {"output": output, "tools": [], "tool_choice": "auto", "parallel_tool_calls": True}
    deltas = [
        {
            "type": "response.output_text.delta",
            "delta": part["text"],
            "item_id": "i",
            "output_index": 0,
            "content_index": 0,
            "logprobs": [],
            "sequence_number": 1,
        }
        for item in output
        for part in item.get("content") or []
    ]
    end = {"type": f"response.{status}", "sequence_number": 2, "response": response | extra}
    return sse([*deltas, end])


async def respond(
    provider: AiProvider, messages: Sequence[Message] = (QUESTION,)
) -> tuple[str, AssistantMessage]:
    async with provider.session() as ai:
        parts = [p async for p in ai.respond(system="S", tools=[TOOL], messages=messages)]
    reply = parts.pop()
    assert isinstance(reply, AssistantMessage)
    return "".join(str(p) for p in parts), reply


async def test_claude_reply_is_sent_back_unchanged() -> None:
    blocks = [
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "text", "text": "Checking."},
        {"type": "tool_use", "id": "t1", "name": "get_cash", "input": {"company_id": 1}},
    ]
    bodies = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            return claude_stream(blocks, "tool_use")
        return claude_stream([{"type": "text", "text": "300.00"}], "end_turn")

    provider = claude(handle)
    streamed, first = await respond(provider)
    assert streamed == first.text == "Checking."
    assert first.tool_calls == [ToolCall(id="t1", name="get_cash", arguments={"company_id": 1})]

    # As it comes back from the database.
    stored = AssistantMessage.model_validate_json(first.model_dump_json())
    results = ToolMessage(results=[ToolOutcome(call_id="t1", name="get_cash", content="{}")])
    _, second = await respond(provider, [QUESTION, stored, results])
    assert second.text == "300.00"
    sent = bodies[1]["messages"]
    assert sent[:1] == bodies[0]["messages"]
    assert sent[1] == {"role": "assistant", "content": blocks}
    assert sent[2]["content"][0]["tool_use_id"] == "t1"
    assert bodies[0]["system"] == "S" and bodies[0]["tools"][0]["name"] == "get_cash"


async def test_openai_reply_is_sent_back_unchanged() -> None:
    output = [
        {"type": "reasoning", "id": "rs", "summary": [], "encrypted_content": "enc"},
        {
            "type": "function_call",
            "id": "fc",
            "call_id": "t1",
            "name": "get_cash",
            "arguments": '{"company_id": 1}',
            "status": "completed",
        },
    ]
    bodies = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            return openai_stream(output)
        text = {"type": "output_text", "text": "300.00", "annotations": []}
        message = {"type": "message", "id": "m", "role": "assistant", "status": "completed"}
        return openai_stream([message | {"content": [text]}])

    provider = gpt(handle)
    _, first = await respond(provider)
    assert first.tool_calls == [ToolCall(id="t1", name="get_cash", arguments={"company_id": 1})]
    results = ToolMessage(results=[ToolOutcome(call_id="t1", name="get_cash", content="{}")])
    streamed, second = await respond(provider, [QUESTION, first, results])
    assert streamed == second.text == "300.00"
    assert bodies[1]["input"][1:3] == output
    assert bodies[1]["input"][3] == {
        "type": "function_call_output",
        "call_id": "t1",
        "output": "{}",
    }
    assert bodies[0]["store"] is False


async def test_a_conversation_can_move_to_the_other_provider() -> None:
    call = ToolCall(id="t1", name="get_cash", arguments={"company_id": 1})
    bodies = []

    def capture_claude(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return claude_stream([{"type": "text", "text": "ok"}], "end_turn")

    def capture_openai(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return openai_stream([])

    results = ToolMessage(results=[ToolOutcome(call_id="t1", name="get_cash", content="{}")])
    for provider, origin in ((claude(capture_claude), "openai"), (gpt(capture_openai), "claude")):
        foreign = AssistantMessage(
            text="Hm.", tool_calls=[call], provider=origin, native=[{"type": "alien"}]
        )
        await respond(provider, [QUESTION, foreign, results])
    assert "alien" not in json.dumps(bodies)
    assert [b["type"] for b in bodies[0]["messages"][1]["content"]] == ["text", "tool_use"]
    assert bodies[1]["input"][2]["type"] == "function_call"


@pytest.mark.parametrize(
    ("stop", "error"),
    [
        ("refusal", AiRefusedError),
        ("max_tokens", AiTooLongError),
        ("model_context_window_exceeded", AiTooLongError),
    ],
)
async def test_claude_never_runs_tools_from_a_cut_off_reply(
    stop: str, error: type[Exception]
) -> None:
    block = {"type": "tool_use", "id": "t1", "name": "get_cash", "input": {}}
    with pytest.raises(error):
        await respond(claude(lambda _: claude_stream([block], stop)))


@pytest.mark.parametrize(
    ("reason", "error"),
    [("content_filter", AiRefusedError), ("max_output_tokens", AiTooLongError)],
)
async def test_openai_incomplete_replies(reason: str, error: type[Exception]) -> None:
    details = {"incomplete_details": {"reason": reason}}
    with pytest.raises(error):
        await respond(gpt(lambda _: openai_stream([], "incomplete", **details)))


@pytest.mark.parametrize("build", [claude, gpt])
@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, AiConfigurationError),
        (401, AiConfigurationError),
        (429, AiBusyError),
        (500, AiUnavailableError),
    ],
)
async def test_http_errors_are_translated_without_leaks(
    build: Callable[[Handler], AiProvider],
    status: int,
    error: type[AiConfigurationError],
    caplog: pytest.LogCaptureFixture,
) -> None:
    body = {
        "type": "error",
        "error": {"type": "x", "message": f"bad {KEY if status == 401 else ''}"},
    }
    with pytest.raises(error) as caught:
        await respond(build(lambda _: httpx2.Response(status, json=body)))
    assert KEY not in caught.value.user_message + caplog.text


@pytest.mark.parametrize("build", [claude, gpt])
async def test_no_connection(build: Callable[[Handler], AiProvider]) -> None:
    def fail(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down")

    with pytest.raises(AiUnavailableError):
        await respond(build(fail))
