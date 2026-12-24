import asyncio
import json
import logging
import socket
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn
from fastapi.testclient import TestClient

from app.ai.messages import AssistantMessage
from app.ai.provider import AiBusyError
from app.config import WebSettings
from app.main import create_app
from tests.unit.fake_odoo import CASH, SALES, entry, fake_odoo
from tests.unit.scripted import ScriptedProvider, connect_to

PASSWORD = "correct horse battery"  # noqa: S105
BALANCE = ("get_account_balance", {"account_code": "1010", "date_to": "2026-12-31"})


def web_settings(folder: Path, **extra: Any) -> WebSettings:
    values = {
        "database_url": f"sqlite+aiosqlite:///{folder / 'data' / 'app.db'}",
        "anthropic_api_key": "unused",
        "mcp_service_token": "t" * 32,
        "web_allowed_hosts": "testserver,test,127.0.0.1",
        "questions_per_minute": 100,
    }
    return WebSettings(_env_file=None, **(values | extra))


@pytest.fixture
def ai() -> ScriptedProvider:
    return ScriptedProvider()


@pytest.fixture
def client(tmp_path: Path, ai: ScriptedProvider) -> Iterator[TestClient]:
    odoo = fake_odoo(entry("2026-12-01", CASH["id"], SALES["id"], "1234.50"))
    app = create_app(web_settings(tmp_path), ai, connect_to(odoo))
    with TestClient(app) as test_client:
        for name in ("amina", "bilal"):
            asyncio.run(app.state.services.auth.create_user(name, PASSWORD))
        yield test_client


def login(client: TestClient, name: str = "amina") -> None:
    response = client.post("/api/auth/login", json={"username": name, "password": PASSWORD})
    assert response.status_code == 200


def ask(client: TestClient, message: str, conversation_id: str | None = None) -> list[Any]:
    body = {"message": message, "conversation_id": conversation_id}
    response = client.post("/api/chat", json=body)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


def test_everything_needs_a_login(client: TestClient) -> None:
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/conversations").status_code == 401
    assert client.get("/api/conversations/x").status_code == 401
    assert client.delete("/api/conversations/x").status_code == 401
    assert client.post("/api/chat", json={"message": "hi"}).status_code == 401


def test_login_and_logout(client: TestClient) -> None:
    for name, password in (("amina", "wrong password"), ("nobody", PASSWORD)):
        response = client.post("/api/auth/login", json={"username": name, "password": password})
        assert response.status_code == 401
        assert response.json()["detail"] == "Wrong user name or password."
    response = client.post("/api/auth/login", json={"username": " Amina", "password": PASSWORD})
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert client.get("/api/auth/me").json() == {"username": "amina", "role": "viewer"}

    token = client.cookies["session"]
    client.post("/api/auth/logout")
    client.cookies.set("session", token)
    assert client.get("/api/auth/me").status_code == 401  # ended on the server too


def test_conversation_is_streamed_saved_and_continued(
    client: TestClient, ai: ScriptedProvider
) -> None:
    login(client)
    ai.steps = [[BALANCE], "Cash holds 1,234.50 PKR.", "Yes, 9,999.00."]
    events = ask(client, "How much cash?")
    assert [e["type"] for e in events] == ["tool_started", "tool_finished", "text", "done"]
    conversation = events[-1]["conversation"]
    assert conversation["title"] == "How much cash?"

    events = ask(client, "Sure?", conversation["id"])
    assert events[-1]["unsupported_figures"] == ["9,999.00"]
    assert len(ai.requests[-1]) == 5  # the earlier turn and the new question

    saved = client.get(f"/api/conversations/{conversation['id']}").json()
    roles = [m["role"] for m in saved["messages"]]
    assert roles == ["user", "assistant", "tool", "assistant", "user", "assistant"]
    assert saved["messages"][2]["results"][0]["data"]["closing_balance"] == "1234.50"
    assert saved["messages"][5]["unsupported_figures"] == ["9,999.00"]
    assert "fiscal_year" not in json.dumps(saved["messages"][0])  # backend context stays hidden


def test_users_cannot_reach_each_others_conversations(
    client: TestClient, ai: ScriptedProvider
) -> None:
    login(client)
    ai.steps = ["Hello."]
    conversation_id = ask(client, "Hi")[-1]["conversation"]["id"]
    login(client, "bilal")
    assert client.get("/api/conversations").json() == []
    url = f"/api/conversations/{conversation_id}"
    assert client.get(url).status_code == client.delete(url).status_code == 404
    body = {"message": "Hi", "conversation_id": conversation_id}
    assert client.post("/api/chat", json=body).status_code == 404

    login(client)
    assert client.delete(url).status_code == 204
    assert client.get(url).status_code == 404


def test_a_failed_turn_is_not_saved_and_can_be_repeated(
    client: TestClient, ai: ScriptedProvider
) -> None:
    login(client)
    ai.steps = ["Hello.", AiBusyError(), "Better."]
    conversation_id = ask(client, "Hi")[-1]["conversation"]["id"]
    error = ask(client, "More", conversation_id)[-1]
    assert (error["type"], error["code"]) == ("error", "ai_busy")
    assert ask(client, "More", conversation_id)[-1]["type"] == "done"
    messages = client.get(f"/api/conversations/{conversation_id}").json()["messages"]
    assert [m["text"] for m in messages] == ["Hi", "Hello.", "More", "Better."]


def test_a_slow_answer_keeps_the_connection_alive(
    client: TestClient, ai: ScriptedProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    login(client)
    monkeypatch.setattr("app.api.chat.PING_SECONDS", 0.001)
    ai.steps = ["Hello."]
    response = client.post("/api/chat", json={"message": "Hi"})
    assert ": ping\n\n" in response.text and '"type":"done"' in response.text


def test_one_answer_at_a_time_per_conversation(client: TestClient, ai: ScriptedProvider) -> None:
    login(client)
    ai.steps = ["Hello."]
    conversation_id = ask(client, "Hi")[-1]["conversation"]["id"]
    client.app.state.services.busy.add(conversation_id)  # type: ignore[attr-defined]
    body = {"message": "Hi", "conversation_id": conversation_id}
    assert client.post("/api/chat", json=body).status_code == 409


def test_bad_questions_are_rejected(client: TestClient) -> None:
    login(client)
    for message in ("", "   ", "x" * 4001):
        assert client.post("/api/chat", json={"message": message}).status_code == 422


def test_secrets_are_stored_hashed_and_the_folder_is_private(
    client: TestClient, tmp_path: Path
) -> None:
    login(client)
    content = (tmp_path / "data" / "app.db").read_bytes()
    assert PASSWORD.encode() not in content
    assert client.cookies["session"].encode() not in content
    assert (tmp_path / "data").stat().st_mode & 0o077 == 0


def test_weak_or_duplicate_users_are_refused(client: TestClient) -> None:
    create = client.app.state.services.auth.create_user  # type: ignore[attr-defined]
    with pytest.raises(ValueError, match="at least"):
        asyncio.run(create("carla", "short"))
    with pytest.raises(ValueError, match="already exists"):
        asyncio.run(create("AMINA", PASSWORD))


def test_health_and_docs(client: TestClient, tmp_path: Path) -> None:
    assert client.get("/health").json() == {"status": "ok"}
    production = create_app(web_settings(tmp_path, app_env="production"), ScriptedProvider())
    with TestClient(production, base_url="https://test") as live:
        assert live.get("/docs").status_code == live.get("/openapi.json").status_code == 404
        asyncio.run(production.state.services.auth.create_user("prod", PASSWORD))
        response = live.post("/api/auth/login", json={"username": "prod", "password": PASSWORD})
        assert "secure" in response.headers["set-cookie"].lower()


class EndlessProvider(ScriptedProvider):
    def __init__(self) -> None:
        super().__init__()
        self.stopped = asyncio.Event()

    async def respond(self, **_: Any) -> AsyncGenerator[str | AssistantMessage]:
        try:
            while True:
                for _word in range(50):  # so that the client leaves while an event is being sent
                    yield "word "
                await asyncio.sleep(0.001)
        finally:
            self.stopped.set()


async def test_stopping_an_answer_ends_it_cleanly_on_the_server(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Over a real connection: the test client cannot disconnect in the middle."""
    ai = EndlessProvider()
    app = create_app(web_settings(tmp_path), ai, connect_to(fake_odoo([])))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_config=None))
        running = asyncio.create_task(server.serve(sockets=[listener]))
        while not server.started:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        services = app.state.services
        await services.auth.create_user("amina", PASSWORD)
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        async with httpx2.AsyncClient(base_url=base, trust_env=False) as http:
            await http.post("/api/auth/login", json={"username": "amina", "password": PASSWORD})
            async with http.stream("POST", "/api/chat", json={"message": "Hi"}) as response:
                async for line in response.aiter_lines():
                    if "word" in line:
                        break
            async with asyncio.timeout(5):
                await ai.stopped.wait()
            assert (await http.get("/api/conversations")).json() == []
        server.should_exit = True
        await running
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []
