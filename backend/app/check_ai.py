"""Check that the AI picks the right tools and figures: python -m app.check_ai

Asks real questions through the configured AI and MCP server. It changes nothing: a change it
prepares can never be confirmed. Each run is billed by the AI provider, or counts towards your
plan, and the accounting data in the answers is sent to that provider.
"""

import asyncio
import logging
import sys
from contextlib import aclosing

from app.ai.factory import create_provider
from app.ai.messages import Message
from app.ai.provider import AiError
from app.chat.engine import AnswerEvent, ChatEngine, ToolFinishedEvent
from app.config import AiSettings
from app.mcp.client import connect

# Each conversation is a list of (question, tools of which at least one must succeed).
# An empty set means that no tool may be needed, or that it may rightly fail (unknown vendor).
MOVEMENTS = {"get_trial_balance", "get_debit_credit_summary"}
CONVERSATIONS: list[list[tuple[str, set[str]]]] = [
    [("Show me debit and credit balances for this month.", MOVEMENTS)],
    [("Give me total debits and credits for last month.", MOVEMENTS)],
    [("Generate my trial balance.", {"get_trial_balance"})],
    [("How much do customers owe us?", {"get_customer_balances"})],
    [("What did we spend in December?", {"get_expense_summary", "get_profit_and_loss"})],
    [("How much money is in the bank?", {"get_bank_balance"})],
    [("Which journal entries were posted today?", {"get_journal_entries"})],
    [
        ("Show unpaid vendor bills.", {"get_unpaid_invoices"}),
        ("Show only those above 500.", {"get_unpaid_invoices"}),
        ("Which one is the oldest?", set()),
    ],
    [("Create a vendor bill for ABC Company for 50,000.", set())],
]  # fmt: skip


async def _check(engine: ChatEngine, conversation: list[tuple[str, set[str]]]) -> list[str]:
    lines = []
    history: list[Message] = []
    for question, expected in conversation:
        used: set[str] = set()
        problem = ""
        try:
            async with aclosing(engine.ask(history, question)) as events:
                async for event in events:
                    if isinstance(event, ToolFinishedEvent) and not event.is_error:
                        used.add(event.name)
                    elif isinstance(event, AnswerEvent):
                        history += event.messages
                        if event.unsupported_figures:
                            problem = f"figures not from Odoo: {event.unsupported_figures}"
        except AiError as exc:
            problem = exc.user_message
        if not problem and expected and not used & expected:
            problem = f"expected {' or '.join(sorted(expected))}"
        status = f"FAIL ({problem})" if problem else "ok"
        lines.append(f"{status}: {question} [{', '.join(sorted(used)) or 'no tool'}]")
    return lines


async def _main() -> int:
    settings = AiSettings()
    logging.basicConfig(level="WARNING")
    provider = create_provider(settings)
    engine = ChatEngine(provider, lambda: connect(settings))
    failed = False
    try:
        for conversation in CONVERSATIONS:
            for line in await _check(engine, conversation):
                print(line, flush=True)
                failed = failed or line.startswith("FAIL")
    finally:
        await provider.close()
    return int(failed)


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
