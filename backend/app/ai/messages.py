"""Conversation messages in a form no AI provider owns, so the provider can be changed."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, TypeAdapter


class ToolSpec(BaseModel):
    name: str
    description: str
    input_schema: dict[str, Any]


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any]


class ToolOutcome(BaseModel):
    call_id: str
    name: str
    content: str  # JSON of the result, or the error text
    is_error: bool = False


class UserMessage(BaseModel):
    role: Literal["user"] = "user"
    text: str
    context: str = ""  # facts added by the backend, such as today's date


class AssistantMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    text: str
    tool_calls: list[ToolCall] = []
    # The reply exactly as the provider sent it. It must be sent back unchanged to that provider;
    # another provider gets `text` and `tool_calls` instead.
    provider: str
    native: list[dict[str, Any]] = []
    # Figures in the text that no tool result contains; the interface warns about them.
    unsupported_figures: list[str] = []


class ToolMessage(BaseModel):
    role: Literal["tool"] = "tool"
    results: list[ToolOutcome]


Message = Annotated[UserMessage | AssistantMessage | ToolMessage, Field(discriminator="role")]
message_adapter: TypeAdapter[Message] = TypeAdapter(Message)
