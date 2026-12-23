import json
import logging
from collections.abc import Callable
from decimal import Decimal

import httpx
import pytest

from app.services.errors import (
    OdooAuthenticationError,
    OdooConnectionError,
    OdooError,
    OdooNotFoundError,
    OdooPermissionError,
    OdooServerError,
    OdooUnknownOutcomeError,
    OdooValidationError,
    OperationNotAllowedError,
)
from app.services.odoo_client import OdooClient
from app.services.odoo_policy import DEFAULT_POLICY, Access
from tests.conftest import SECRET, make_settings

WRITE_POLICY = {"account.move": {"create": Access.WRITE}}


class Server:
    """Scripted Odoo: each reply is a response or an exception; the last one repeats."""

    def __init__(self, *replies: httpx.Response | Exception) -> None:
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


def client_for(server: Callable[[httpx.Request], httpx.Response], **kwargs: object) -> OdooClient:
    return OdooClient(
        make_settings(),
        transport=httpx.MockTransport(server),
        retry_delay=0,
        **kwargs,  # type: ignore[arg-type]
    )


def odoo_error(status: int, name: str, message: str = "boom") -> httpx.Response:
    body = {"name": name, "message": message, "debug": "Traceback: secret internals"}
    return httpx.Response(status, json=body)


async def test_request_format() -> None:
    server = Server(httpx.Response(200, json=[]))
    async with client_for(server) as client:
        await client.call(
            "account.move", "search_read", domain=[["id", "=", 1]], context={"lang": "en_US"}
        )
    request = server.requests[0]
    assert str(request.url) == "https://odoo.test/json/2/account.move/search_read"
    assert request.headers["Authorization"] == f"bearer {SECRET}"
    assert request.headers["X-Odoo-Database"] == "testdb"
    assert json.loads(request.content) == {
        "domain": [["id", "=", 1]],
        "context": {"lang": "en_US"},
    }


async def test_amounts_are_exact_decimals() -> None:
    server = Server(httpx.Response(200, content=b'[{"debit:sum": 0.1, "credit:sum": 7363.20}]'))
    async with client_for(server) as client:
        row = (await client.call("account.move.line", "formatted_read_group"))[0]
    assert row["debit:sum"] + Decimal("0.2") == Decimal("0.3")
    assert row["credit:sum"] == Decimal("7363.20")


@pytest.mark.parametrize(
    ("model", "method", "context"),
    [
        ("ir.config_parameter", "search_read", {}),
        ("account.move", "unlink", {}),
        ("account.move", "create", {}),
        ("account.move", "search_read", {"check_move_validity": False}),
    ],
)
async def test_anything_off_the_allowlist_is_never_sent(
    model: str, method: str, context: dict[str, object]
) -> None:
    server = Server(httpx.Response(200, json=[]))
    async with client_for(server) as client:
        with pytest.raises(OperationNotAllowedError):
            await client.call(model, method, context=context)
    assert server.requests == []


def test_default_policy_is_read_only() -> None:
    assert {a for methods in DEFAULT_POLICY.values() for a in methods.values()} == {Access.READ}


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (odoo_error(401, "werkzeug.exceptions.Unauthorized"), OdooAuthenticationError),
        (odoo_error(403, "odoo.exceptions.AccessError"), OdooPermissionError),
        (odoo_error(500, "psycopg2.errors.ReadOnlySqlTransaction"), OdooPermissionError),
        (odoo_error(404, "odoo.exceptions.MissingError"), OdooNotFoundError),
        (odoo_error(422, "odoo.exceptions.ValidationError"), OdooValidationError),
        (odoo_error(422, "werkzeug.exceptions.UnprocessableEntity"), OdooServerError),
        (odoo_error(500, "builtins.ValueError"), OdooServerError),
        (httpx.Response(302, headers={"Location": "https://evil.test"}), OdooConnectionError),
        (httpx.Response(200, text="<html>"), OdooServerError),
    ],
)
async def test_error_mapping(response: httpx.Response, expected: type[OdooError]) -> None:
    server = Server(response)
    async with client_for(server) as client:
        with pytest.raises(expected) as caught:
            await client.call("account.move", "search_read")
    assert type(caught.value) is expected
    assert "Traceback" not in caught.value.user_message
    assert len(server.requests) == 1


async def test_only_business_messages_reach_the_user() -> None:
    async with client_for(Server(odoo_error(422, "odoo.exceptions.UserError", "Unbalanced"))) as c:
        with pytest.raises(OdooValidationError, match="Unbalanced"):
            await c.call("account.move", "search_read")
    async with client_for(Server(odoo_error(500, "builtins.KeyError", "internal"))) as c:
        with pytest.raises(OdooServerError) as caught:
            await c.call("account.move", "search_read")
    assert "internal" not in caught.value.user_message.replace("internal error", "")


@pytest.mark.parametrize(
    "failure", [httpx.Response(503), httpx.ReadTimeout("t"), httpx.ConnectError("c")]
)
async def test_reads_recover_from_transient_failures(failure: httpx.Response | Exception) -> None:
    server = Server(failure, httpx.Response(200, json=[]))
    async with client_for(server) as client:
        assert await client.call("account.move", "search_read") == []
    assert len(server.requests) == 2


async def test_reads_give_up_after_three_attempts() -> None:
    server = Server(httpx.Response(503))
    async with client_for(server) as client:
        with pytest.raises(OdooConnectionError):
            await client.call("account.move", "search_read")
    assert len(server.requests) == 3


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (httpx.ReadTimeout("t"), OdooUnknownOutcomeError),
        (httpx.RemoteProtocolError("p"), OdooUnknownOutcomeError),
        (httpx.Response(504), OdooUnknownOutcomeError),
        (httpx.Response(200, text="<html>"), OdooUnknownOutcomeError),
        (httpx.ConnectError("c"), OdooConnectionError),
        (httpx.Response(429), OdooConnectionError),
    ],
)
async def test_writes_are_never_repeated(
    failure: httpx.Response | Exception, expected: type[OdooError]
) -> None:
    server = Server(failure)
    async with client_for(server, policy=WRITE_POLICY) as client:
        with pytest.raises(expected):
            await client.call("account.move", "create", vals_list=[{}])
    assert len(server.requests) == 1


async def test_logs_hold_no_secrets_or_data(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    async with client_for(Server(httpx.Response(200, json=[{"name": "ACME payroll"}]))) as client:
        await client.call("account.move", "search_read", domain=[["ref", "=", "private-ref"]])
    assert "account.move.search_read" in caplog.text
    for private in (SECRET, "private-ref", "ACME payroll"):
        assert private not in caplog.text


async def test_version_lookup_does_not_send_the_key() -> None:
    server = Server(httpx.Response(200, json={"version": "20.0"}))
    async with client_for(server) as client:
        assert await client.server_version() == "20.0"
    assert SECRET not in str(server.requests[0].headers.raw)
