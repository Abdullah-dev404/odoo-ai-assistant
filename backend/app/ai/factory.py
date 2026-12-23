"""Create the configured AI provider. The rest of the app never names one."""

import anthropic
import openai

from app.ai.claude import ClaudeProvider
from app.ai.openai import OpenAiProvider
from app.ai.provider import AiProvider
from app.config import AiSettings

TIMEOUT_SECONDS = 300


def create_provider(settings: AiSettings) -> AiProvider:
    # AiSettings guarantees that the chosen provider has what it needs.
    if settings.ai_provider == "openai" and settings.openai_api_key and settings.openai_model:
        return OpenAiProvider(
            openai.AsyncOpenAI(
                api_key=settings.openai_api_key.get_secret_value(), timeout=TIMEOUT_SECONDS
            ),
            settings.openai_model,
        )
    if not settings.anthropic_api_key:
        raise ValueError("No AI provider is configured")
    return ClaudeProvider(
        anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key.get_secret_value(), timeout=TIMEOUT_SECONDS
        ),
        settings.claude_model,
        settings.claude_effort,
    )
