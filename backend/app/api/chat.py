import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, StringConstraints

from app.ai.messages import AssistantMessage, Message, UserMessage
from app.ai.provider import AiError
from app.api.dependencies import (
    ConversationDep,
    Services,
    ServicesDep,
    UserDep,
    find_conversation,
    too_many,
)
from app.chat.engine import AnswerEvent, TextEvent, ToolFinishedEvent, ToolStartedEvent
from app.chat.operations import OperationView
from app.db.models import Conversation, User
from app.security.permissions import changes_allowed

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["chat"])


class ConversationInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    created_at: datetime
    updated_at: datetime


class ToolResultView(BaseModel):
    name: str
    is_error: bool
    data: Any


class MessageView(BaseModel):
    role: Literal["user", "assistant", "tool"]
    text: str = ""
    unsupported_figures: list[str] = []
    results: list[ToolResultView] = []


class ConversationView(ConversationInfo):
    messages: list[MessageView]
    operations: list[OperationView]


class Question(BaseModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    conversation_id: str | None = None


class DoneEvent(BaseModel):
    type: Literal["done"] = "done"
    conversation: ConversationInfo
    unsupported_figures: list[str]


class ErrorEvent(BaseModel):
    type: Literal["error"] = "error"
    code: str
    message: str


PING_SECONDS = 15  # keeps proxies from closing a quiet connection

StreamEvent = TextEvent | ToolStartedEvent | ToolFinishedEvent | DoneEvent | ErrorEvent


def _view(message: Message) -> MessageView:
    """What the interface shows. Provider data and backend context stay on the server."""
    if isinstance(message, UserMessage):
        return MessageView(role="user", text=message.text)
    if isinstance(message, AssistantMessage):
        return MessageView(
            role="assistant",
            text=message.text,
            unsupported_figures=message.unsupported_figures,
        )
    return MessageView(
        role="tool",
        results=[
            ToolResultView(
                name=result.name,
                is_error=result.is_error,
                data=result.content if result.is_error else json.loads(result.content),
            )
            for result in message.results
        ],
    )


@router.get("/conversations")
async def list_conversations(user: UserDep, services: ServicesDep) -> list[ConversationInfo]:
    return [
        ConversationInfo.model_validate(c) for c in await services.history.conversations(user.id)
    ]


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation: ConversationDep, services: ServicesDep
) -> ConversationView:
    messages = await services.history.messages(conversation)
    return ConversationView(
        **ConversationInfo.model_validate(conversation).model_dump(),
        messages=[_view(message) for message in messages],
        operations=await services.operations.in_conversation(conversation),
    )


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(conversation: ConversationDep, services: ServicesDep) -> None:
    if conversation.id in services.busy:
        raise HTTPException(status.HTTP_409_CONFLICT, "Wait for the current answer to finish.")
    await services.operations.cancel_pending(conversation)
    await services.history.delete(conversation)


async def _open_conversation(
    question: Question, user: UserDep, services: ServicesDep
) -> AsyncIterator[Conversation | None]:
    """Runs before the stream starts, so that problems still get a proper HTTP status."""
    if seconds := services.usage.question(user.id):
        raise too_many("You have reached the limit of questions.", seconds)
    if question.conversation_id is None:
        yield None
        return
    conversation = await find_conversation(services, user, question.conversation_id)
    if conversation.id in services.busy:
        raise HTTPException(status.HTTP_409_CONFLICT, "Wait for the current answer to finish.")
    services.busy.add(conversation.id)
    try:
        yield conversation
    finally:
        services.busy.discard(conversation.id)


async def _produce(
    question: Question,
    user: User,
    services: Services,
    conversation: Conversation | None,
    queue: asyncio.Queue[StreamEvent],
) -> None:
    """Put every event of one turn in the queue. The last one is `done` or `error`."""
    try:
        history = await services.history.messages(conversation) if conversation else []
        changes = await services.operations.summary(conversation) if conversation else []
        async with aclosing(
            services.engine.ask(history, question.message, changes, changes_allowed(user.role))
        ) as events:
            async for event in events:
                if not isinstance(event, AnswerEvent):
                    queue.put_nowait(event)
                    continue
                saved = await services.history.save_turn(
                    user.id, conversation, event.messages, event.proposals
                )
                queue.put_nowait(
                    DoneEvent(
                        conversation=ConversationInfo.model_validate(saved),
                        unsupported_figures=event.unsupported_figures,
                    )
                )
    except AiError as exc:
        queue.put_nowait(ErrorEvent(code=exc.code, message=exc.user_message))
    except Exception:
        logger.exception("Chat request failed")
        message = "Something went wrong. Please try again."
        queue.put_nowait(ErrorEvent(code="internal", message=message))


async def _start_turn(
    question: Question,
    user: UserDep,
    services: ServicesDep,
    conversation: Annotated[Conversation | None, Depends(_open_conversation)],
) -> AsyncIterator[asyncio.Queue[StreamEvent]]:
    """Answer in a task of its own, which ends with the request.

    The MCP connection must be closed by the task that opened it. A streaming response cannot
    promise that when the client disconnects in the middle.
    """
    queue: asyncio.Queue[StreamEvent] = asyncio.Queue()
    task = asyncio.create_task(_produce(question, user, services, conversation, queue))
    try:
        yield queue
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _as_sse(turn: asyncio.Queue[StreamEvent]) -> AsyncIterator[str]:
    while True:
        try:
            event = await asyncio.wait_for(turn.get(), PING_SECONDS)
        except TimeoutError:
            yield ": ping\n\n"
            continue
        yield f"data: {event.model_dump_json()}\n\n"
        if isinstance(event, DoneEvent | ErrorEvent):
            return


@router.post("/chat")
async def chat(
    turn: Annotated[asyncio.Queue[StreamEvent], Depends(_start_turn)],
) -> StreamingResponse:
    """Answer one question as server-sent events. The last event is `done` or `error`.

    A turn is saved only when it is complete, so after an error the question can be sent again.
    """
    headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
    return StreamingResponse(_as_sse(turn), media_type="text/event-stream", headers=headers)
