from collections.abc import Sequence

import httpx2
import pytest

from app.ai.messages import Message, ToolMessage, UserMessage
from app.ai.provider import AiBusyError
from app.chat.engine import (
    MAX_ROUNDS,
    AnswerEvent,
    ChatEngine,
    Event,
    OdooUnavailableError,
    ToolFinishedEvent,
    ToolsUnavailableError,
    TooManyStepsError,
)
from app.services.errors import OdooConnectionError
from tests.unit.fake_odoo import CASH, MAIN, SALES, entry, fake_odoo
from tests.unit.scripted import ScriptedProvider, connect_to

LINES = entry("2026-12-01", CASH["id"], SALES["id"], "1234.50")
BALANCE = ("get_account_balance", {"account_code": "1010", "date_to": "2026-12-31"})


async def ask(
    provider: ScriptedProvider, history: Sequence[Message] = (), question: str = "Cash?"
) -> list[Event]:
    async with fake_odoo(LINES) as odoo:
        engine = ChatEngine(provider, connect_to(odoo))
        return [event async for event in engine.ask(history, question)]


async def test_question_tool_answer() -> None:
    provider = ScriptedProvider([BALANCE], "Cash holds 1,234.50 PKR.")
    events = await ask(provider)
    assert [e.type for e in events] == ["tool_started", "tool_finished", "text", "answer"]
    finished, answer = events[1], events[-1]
    assert isinstance(finished, ToolFinishedEvent) and isinstance(answer, AnswerEvent)
    assert finished.data["closing_balance"] == "1234.50"
    assert [m.role for m in answer.messages] == ["user", "assistant", "tool", "assistant"]
    assert answer.unsupported_figures == []


async def test_the_ai_is_told_the_date_and_fiscal_year() -> None:
    provider = ScriptedProvider("Hello.")
    await ask(provider)
    question = provider.requests[0][0]
    assert isinstance(question, UserMessage)
    assert '"today"' in question.context and '"fiscal_year_from"' in question.context
    assert "get_accounting_context" not in provider.tools


async def test_a_figure_the_ai_made_up_is_reported() -> None:
    events = await ask(ScriptedProvider([BALANCE], "Cash holds 1,243.50 PKR."))
    assert isinstance(events[-1], AnswerEvent)
    assert events[-1].unsupported_figures == ["1,243.50"]


async def test_follow_up_sees_the_whole_conversation() -> None:
    first = (await ask(ScriptedProvider([BALANCE], "1,234.50")))[-1]
    assert isinstance(first, AnswerEvent)
    provider = ScriptedProvider("Still 1,234.50.")
    last = (await ask(provider, first.messages, "And now?"))[-1]
    assert provider.requests[0][:4] == first.messages
    assert isinstance(last, AnswerEvent) and last.unsupported_figures == []
    assert len(last.messages) == 2  # only what is new


async def test_invented_tools_and_arguments_are_refused_and_reported_to_the_ai() -> None:
    calls = [("delete_everything", {}), ("get_trial_balance", {"color": "red"})]
    provider = ScriptedProvider(calls, "Sorry.")
    await ask(provider)
    results = provider.requests[1][-1]
    assert isinstance(results, ToolMessage)
    assert [r.is_error for r in results.results] == [True, True]
    assert "does not exist" in results.results[0].content
    assert "color" in results.results[1].content


async def test_endless_tool_calls_stop() -> None:
    with pytest.raises(TooManyStepsError):
        await ask(ScriptedProvider(*[[BALANCE]] * MAX_ROUNDS))


async def test_ai_errors_pass_through() -> None:
    with pytest.raises(AiBusyError):
        await ask(ScriptedProvider(AiBusyError()))


async def test_odoo_down_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    async with fake_odoo(LINES) as odoo:

        async def fail(*args: object, **kwargs: object) -> None:
            raise OdooConnectionError

        monkeypatch.setattr(odoo, "call", fail)
        engine = ChatEngine(ScriptedProvider("unused"), connect_to(odoo))
        with pytest.raises(OdooUnavailableError, match="could not be reached"):
            [event async for event in engine.ask([], "Cash?")]


async def test_mcp_server_down_is_explained() -> None:
    def connect() -> None:
        raise httpx2.ConnectError("refused")

    engine = ChatEngine(ScriptedProvider("unused"), connect)  # type: ignore[arg-type]
    with pytest.raises(ToolsUnavailableError):
        [event async for event in engine.ask([], "Cash?")]


async def test_context_lists_every_company() -> None:
    companies = [MAIN, MAIN | {"id": 2, "name": "Other"}]
    provider = ScriptedProvider("Which company?")
    async with fake_odoo([], companies) as odoo:
        engine = ChatEngine(provider, connect_to(odoo))
        [event async for event in engine.ask([], "Cash?")]
    question = provider.requests[0][0]
    assert isinstance(question, UserMessage)
    assert "Main Co" in question.context and "Other" in question.context
