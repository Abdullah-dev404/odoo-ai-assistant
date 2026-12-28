"""What every AI provider must offer, and the errors it may raise."""

from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, Sequence
from contextlib import AbstractAsyncContextManager, nullcontext
from typing import Protocol

from app.ai.messages import AssistantMessage, Message, ToolSpec


class AiError(Exception):
    """`user_message` is safe to show; the original error may hold account details."""

    code = "ai_error"
    user_message = "The AI service could not answer. Please try again."


class AiConfigurationError(AiError):
    code = "ai_configuration"
    user_message = (
        "The AI service rejected this app's API key, account or model. Check the AI settings."
    )


class AiBusyError(AiError):
    code = "ai_busy"
    user_message = "The AI service is busy or its usage limit is reached. Try again in a minute."


class AiUnavailableError(AiError):
    code = "ai_unavailable"
    user_message = "The AI service cannot be reached. Try again shortly."


class AiRefusedError(AiError):
    code = "ai_refused"
    user_message = "The AI service declined to answer this message. Try rephrasing it."


class AiTooLongError(AiError):
    code = "ai_too_long"
    user_message = "This is too long for one answer. Narrow the question or start a new chat."


class AiSession(Protocol):
    def respond(
        self, *, system: str, tools: Sequence[ToolSpec], messages: Sequence[Message]
    ) -> AsyncGenerator[str | AssistantMessage]:
        """Yield pieces of text as they arrive, then the complete reply once, last."""
        ...


class AiProvider(Protocol):
    def session(self) -> AbstractAsyncContextManager[AiSession]:
        """Open for one question. It may take several replies, with tool results in between."""
        ...

    async def close(self) -> None: ...


class StatelessProvider(ABC):
    """For services that get the whole conversation with every request."""

    @abstractmethod
    def respond(
        self, *, system: str, tools: Sequence[ToolSpec], messages: Sequence[Message]
    ) -> AsyncGenerator[str | AssistantMessage]: ...

    def session(self) -> AbstractAsyncContextManager[AiSession]:
        return nullcontext(self)
