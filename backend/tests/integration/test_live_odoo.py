"""Runs against a real, NON-PRODUCTION Odoo. Skipped unless ODOO_TEST_* are set."""

import os
from collections.abc import AsyncIterator
from decimal import Decimal

import pytest

from app.services.connection_service import check_connection
from app.services.errors import (
    OdooAuthenticationError,
    OdooNotFoundError,
    OdooPermissionError,
    OdooServerError,
    OdooValidationError,
)
from app.services.odoo_client import OdooClient
from app.services.odoo_policy import Access
from tests.conftest import make_settings

URL = os.getenv("ODOO_TEST_URL", "")
DATABASE = os.getenv("ODOO_TEST_DATABASE", "")
KEY = os.getenv("ODOO_TEST_API_KEY", "")
UNPRIVILEGED_KEY = os.getenv("ODOO_TEST_UNPRIVILEGED_API_KEY", "")
READONLY_KEY = os.getenv("ODOO_TEST_READONLY_API_KEY", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (URL and DATABASE and KEY), reason="ODOO_TEST_* not set"),
]

CREATE_POLICY = {"account.move": {"create": Access.WRITE}}


def live(key: str = KEY, **kwargs: object) -> OdooClient:
    settings = make_settings(odoo_url=URL, odoo_database=DATABASE, odoo_api_key=key)
    return OdooClient(settings, **kwargs)  # type: ignore[arg-type]


@pytest.fixture
async def client() -> AsyncIterator[OdooClient]:
    async with live() as c:
        yield c


async def test_connection_check(client: OdooClient) -> None:
    report = await check_connection(client, key_expires_on=None)
    assert report.can_read_accounting
    assert report.companies


async def test_posted_lines_balance(client: OdooClient) -> None:
    totals = await client.call(
        "account.move.line",
        "formatted_read_group",
        domain=[["parent_state", "=", "posted"]],
        aggregates=["debit:sum", "credit:sum"],
    )
    assert isinstance(totals[0]["debit:sum"], Decimal)
    assert totals[0]["debit:sum"] == totals[0]["credit:sum"] > 0


async def test_wrong_key() -> None:
    async with live("wrong") as c:
        with pytest.raises(OdooAuthenticationError):
            await c.call("res.users", "context_get")


async def test_business_rule_message_is_kept() -> None:
    line = [0, 0, {"name": "no account", "debit": 5}]
    async with live(policy=CREATE_POLICY) as c:
        with pytest.raises(OdooValidationError) as caught:
            await c.call("account.move", "create", vals_list=[{"line_ids": [line]}])
    assert "account" in caught.value.user_message


async def test_bad_field_and_missing_model(client: OdooClient) -> None:
    with pytest.raises(OdooServerError):
        await client.call("account.move", "search_read", fields=["no_such_field"])
    async with live(policy={"no.model": {"search_read": Access.READ}}) as c:
        with pytest.raises(OdooNotFoundError):
            await c.call("no.model", "search_read")


@pytest.mark.skipif(not UNPRIVILEGED_KEY, reason="no unprivileged key")
async def test_user_without_accounting_rights() -> None:
    async with live(UNPRIVILEGED_KEY) as c:
        assert not (await check_connection(c, key_expires_on=None)).can_read_accounting
        with pytest.raises(OdooPermissionError):
            await c.call("account.move", "search_read", limit=1)


@pytest.mark.skipif(not READONLY_KEY, reason="no read-only key")
async def test_read_only_key_reads_but_cannot_write() -> None:
    async with live(READONLY_KEY) as c:
        assert (await check_connection(c, key_expires_on=None)).can_read_accounting
        assert await c.call(
            "account.move.line", "formatted_read_group", domain=[], aggregates=["debit:sum"]
        )
        before = await c.call("account.move", "search_count", domain=[])
    async with live(READONLY_KEY, policy=CREATE_POLICY) as c:
        with pytest.raises(OdooPermissionError, match="read-only"):
            await c.call("account.move", "create", vals_list=[{"move_type": "entry"}])
    async with live() as c:
        assert await c.call("account.move", "search_count", domain=[]) == before
