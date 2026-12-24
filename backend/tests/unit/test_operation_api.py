"""From question to change: who may confirm, how often, and what is recorded."""

import asyncio
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import delete, select, update
from sqlalchemy.exc import DatabaseError

from app.db.models import AuditEntry, Operation, utc_now
from app.main import create_app
from app.security.permissions import Role
from app.services.operations import common
from app.services.operations.service import OperationService
from tests.unit.changing_odoo import ChangingOdoo
from tests.unit.scripted import ScriptedProvider, connect_to
from tests.unit.test_api import PASSWORD, ask, login, web_settings

BILL = (
    "create_vendor_bill",
    {
        "partner_name": "ABC Company",
        "reference": "V-1",
        "lines": [{"description": "Chairs", "unit_price": "50000"}],
    },
)


@pytest.fixture
def books() -> ChangingOdoo:
    return ChangingOdoo()


@pytest.fixture
def ai() -> ScriptedProvider:
    return ScriptedProvider([BILL], "Please check the card.")


class Switch:
    """The connection to the MCP server, which a test can cut."""

    def __init__(self, books: ChangingOdoo) -> None:
        odoo = books.client()
        self._connect = connect_to(odoo, OperationService(odoo, SecretStr("t" * 32)))
        self.down = False

    def __call__(self) -> AbstractAsyncContextManager[Any]:
        if not self.down:
            return self._connect()

        @asynccontextmanager
        async def refuse() -> Any:
            raise OSError("down")
            yield

        return refuse()


@pytest.fixture
def switch(books: ChangingOdoo) -> Switch:
    return Switch(books)


@pytest.fixture
def client(
    tmp_path: Path, ai: ScriptedProvider, switch: Switch, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setattr(common, "LOOKUP_DELAYS", (0,))
    app = create_app(web_settings(tmp_path), ai, switch)
    with TestClient(app) as test_client:
        for name in ("amina", "bilal"):
            asyncio.run(app.state.services.auth.create_user(name, PASSWORD, Role.ACCOUNTANT))
        login(test_client)
        yield test_client


def propose(client: TestClient) -> tuple[str, str]:
    """The conversation's and the proposal's ID."""
    events = ask(client, "Create a bill for ABC Company")
    data = next(e["data"] for e in events if e["type"] == "tool_finished")
    assert events[-1]["type"] == "done", events
    return events[-1]["conversation"]["id"], data["proposal_id"]


def decide(client: TestClient, operation: str, what: str = "confirm") -> Any:
    response = client.post(f"/api/operations/{operation}/{what}")
    assert response.status_code == 200, response.text
    return response.json()


def app_of(client: TestClient) -> FastAPI:
    assert isinstance(client.app, FastAPI)
    return client.app


def in_database(client: TestClient, statement: Any) -> Any:
    async def run() -> Any:
        async with app_of(client).state.services.operations._db.session.begin() as session:
            result = await session.execute(statement)
            return result.all() if statement.is_select else None

    return asyncio.run(run())


def events_logged(client: TestClient) -> list[str]:
    rows = in_database(
        client,
        select(AuditEntry.event).where(AuditEntry.operation_id != "").order_by(AuditEntry.id),
    )
    return [row[0] for row in rows]


def test_confirm_executes_once_and_the_ai_learns_the_outcome(
    client: TestClient, books: ChangingOdoo, ai: ScriptedProvider
) -> None:
    conversation, operation = propose(client)
    assert books.writes == []
    view = client.get(f"/api/conversations/{conversation}").json()
    assert view["operations"][0]["status"] == "pending"

    done = decide(client, operation)
    assert done["status"] == "done"
    assert done["result"]["record_id"] == 1 and done["result"]["status"] == "draft"
    assert decide(client, operation) == done  # a repeated request only reports
    assert decide(client, operation, "cancel") == done
    assert len(books.writes) == 1
    assert events_logged(client) == ["prepared", "confirmed", "done"]

    ai.steps = ["It is draft #1, total 57500.00."]
    last = ask(client, "Is it done?", conversation)[-1]
    assert last["unsupported_figures"] == []
    context = ai.requests[-1][-1].context  # type: ignore[union-attr]
    assert "<proposed_changes>" in context and '"status": "done"' in context


def test_simultaneous_clicks_execute_once(client: TestClient, books: ChangingOdoo) -> None:
    _, operation = propose(client)
    with ThreadPoolExecutor(6) as pool:
        states = [s["status"] for s in pool.map(lambda _: decide(client, operation), range(6))]
    assert set(states) <= {"done", "executing"} and "done" in states
    assert len(books.writes) == 1


def test_the_seal_reaches_neither_the_ai_nor_the_browser(
    client: TestClient, ai: ScriptedProvider
) -> None:
    conversation, _ = propose(client)
    seal = in_database(client, select(Operation.seal))[0][0]
    sent = json.dumps([[m.model_dump(mode="json") for m in r] for r in ai.requests])
    shown = client.get(f"/api/conversations/{conversation}").text
    for text in (sent, shown):
        assert seal not in text and '"seal"' not in text


def test_the_ai_cannot_execute(
    client: TestClient, books: ChangingOdoo, ai: ScriptedProvider
) -> None:
    propose(client)
    assert "create_vendor_bill" in ai.tools
    assert "execute_confirmed_operation" not in ai.tools
    seal = in_database(client, select(Operation.seal))[0][0]
    ai.steps = [[("execute_confirmed_operation", {"seal": seal})], "Done!"]
    events = ask(client, "Yes, confirm it")
    assert next(e for e in events if e["type"] == "tool_finished")["is_error"]
    assert books.writes == []


def test_only_the_owner_decides(client: TestClient, books: ChangingOdoo) -> None:
    _, operation = propose(client)
    login(client, "bilal")
    for what in ("confirm", "cancel"):
        assert client.post(f"/api/operations/{operation}/{what}").status_code == 404
    client.cookies.clear()
    assert client.post(f"/api/operations/{operation}/confirm").status_code == 401
    assert books.writes == []
    login(client)
    assert decide(client, operation)["status"] == "done"


def test_cancelled_and_expired_proposals_do_nothing(
    client: TestClient, books: ChangingOdoo, ai: ScriptedProvider
) -> None:
    _, operation = propose(client)
    assert decide(client, operation, "cancel")["status"] == "cancelled"
    assert decide(client, operation)["status"] == "cancelled"
    ai.steps = [[BILL], "Again."]
    _, late = propose(client)
    past = utc_now() - timedelta(seconds=1)
    in_database(client, update(Operation).where(Operation.id == late).values(expires_at=past))
    assert decide(client, late)["status"] == "expired"
    assert books.writes == []


def test_deleting_the_conversation_cancels_its_proposals_but_keeps_the_log(
    client: TestClient, books: ChangingOdoo
) -> None:
    conversation, operation = propose(client)
    assert client.delete(f"/api/conversations/{conversation}").status_code == 204
    assert decide(client, operation)["status"] == "cancelled"
    assert books.writes == [] and events_logged(client) == ["prepared", "cancelled"]


def test_a_refusal_is_explained_and_a_lost_answer_is_not_called_a_failure(
    client: TestClient, books: ChangingOdoo, ai: ScriptedProvider, switch: Switch
) -> None:
    _, operation = propose(client)
    books.fail["account.move/create"] = "refuse"
    refused = decide(client, operation)
    assert refused["status"] == "failed" and "[" not in refused["error"]

    ai.steps = [[BILL], "Again."]
    _, operation = propose(client)
    books.fail["account.move/create"] = "before"
    lost = decide(client, operation)
    assert lost["status"] == "unknown" and "Check in Odoo" in lost["error"]

    ai.steps = [[BILL], "Again."]
    _, operation = propose(client)
    switch.down = True
    offline = decide(client, operation)
    assert offline["status"] == "failed" and "Nothing was changed" in offline["error"]
    assert books.writes == []


def test_a_change_interrupted_by_a_restart_becomes_unknown(client: TestClient) -> None:
    _, operation = propose(client)
    in_database(client, update(Operation).values(status="executing"))
    asyncio.run(app_of(client).state.services.operations.recover())
    assert decide(client, operation)["status"] == "unknown"
    assert events_logged(client)[-1] == "unknown"


def test_the_audit_log_cannot_be_changed(client: TestClient) -> None:
    propose(client)
    for statement in (update(AuditEntry).values(event="x"), delete(AuditEntry)):
        with pytest.raises(DatabaseError, match="cannot be changed"):
            in_database(client, statement)


def test_a_failed_turn_leaves_no_proposal(client: TestClient, ai: ScriptedProvider) -> None:
    ai.steps = [[BILL]] * 13  # never comes to an answer
    assert ask(client, "Create it")[-1]["type"] == "error"
    assert in_database(client, select(Operation.id)) == []
