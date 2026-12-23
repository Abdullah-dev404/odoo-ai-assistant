"""Chat in the terminal, without login or saved history: python -m app.try_chat ["question"]"""

import asyncio
import logging
import sys
from contextlib import aclosing

from app.ai.factory import create_provider
from app.ai.messages import Message
from app.ai.provider import AiError
from app.chat.engine import AnswerEvent, ChatEngine, TextEvent, ToolFinishedEvent, ToolStartedEvent
from app.config import AiSettings
from app.mcp.client import connect


async def _answer(engine: ChatEngine, history: list[Message], question: str) -> bool:
    try:
        async with aclosing(engine.ask(history, question)) as events:
            async for event in events:
                if isinstance(event, TextEvent):
                    print(event.text, end="", flush=True)
                elif isinstance(event, ToolStartedEvent):
                    print(f"\n[looking up: {event.title}]", flush=True)
                elif isinstance(event, ToolFinishedEvent) and event.is_error:
                    print(f"[failed: {event.data}]")
                elif isinstance(event, AnswerEvent):
                    history += event.messages
                    if event.unsupported_figures:
                        figures = ", ".join(event.unsupported_figures)
                        print(f"\n[Warning: not found in the Odoo results: {figures}]")
        print()
        return True
    except AiError as exc:
        print(f"\nError: {exc.user_message}")
        return False


async def _main(questions: list[str]) -> int:
    settings = AiSettings()
    logging.basicConfig(level="WARNING")
    provider = create_provider(settings)
    engine = ChatEngine(provider, lambda: connect(settings))
    history: list[Message] = []
    try:
        if questions:
            results = [await _answer(engine, history, question) for question in questions]
            return 0 if all(results) else 1
        print("Ask about your accounting. An empty line ends the chat.")
        while question := (await asyncio.to_thread(input, "\n> ")).strip():
            await _answer(engine, history, question)
        return 0
    finally:
        await provider.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
