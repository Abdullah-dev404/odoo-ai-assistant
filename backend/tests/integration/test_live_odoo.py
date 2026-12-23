"""Runs against a real, NON-PRODUCTION Odoo. Skipped unless ODOO_TEST_* are set."""

import os
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal

import pytest

from app.services.accounting_service import AccountingService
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


async def test_account_balances_match_the_sum_of_their_lines(client: OdooClient) -> None:
    """Checks every account the slow way: read each line and add it up here."""
    service = AccountingService(client)
    companies = await client.call("res.company", "search_read", domain=[], fields=["name"])
    company = companies[0]["id"]
    chart = await service.get_chart_of_accounts(company_id=company, limit=500)
    assert not chart.truncated
    lines = await client.call(
        "account.move.line",
        "search_read",
        domain=[["parent_state", "=", "posted"], ["company_id", "=", company]],
        fields=["account_id", "debit", "credit", "date"],
    )
    used = {row["account_id"][0] for row in lines}
    start, end = date(2026, 12, 1), date(2026, 12, 31)
    checked = 0
    for account in chart.accounts:
        if account.id not in used:
            continue
        mine = [row for row in lines if row["account_id"][0] == account.id]
        restarts = account.account_type.startswith(("income", "expense", "equity_unaffected"))
        result = await service.get_account_balance(
            account_id=account.id, date_from=start, date_to=end, company_id=company
        )
        since = "2026-01-01" if restarts else "0000"
        before = [r for r in mine if since <= r["date"] < start.isoformat()]
        during = [r for r in mine if start.isoformat() <= r["date"] <= end.isoformat()]
        assert result.opening_balance == sum((r["debit"] - r["credit"] for r in before), Decimal())
        assert result.total_debit == sum((r["debit"] for r in during), Decimal())
        assert result.total_credit == sum((r["credit"] for r in during), Decimal())
        checked += 1
    assert checked > 5


async def test_account_search_by_code_and_name(client: OdooClient) -> None:
    service = AccountingService(client)
    company = (await client.call("res.company", "search_read", domain=[], fields=["name"]))[0]["id"]
    everything = await service.get_chart_of_accounts(company_id=company, limit=500)
    sample = everything.accounts[0]
    for text in (sample.code, sample.name):
        found = await service.get_chart_of_accounts(company_id=company, search=text)
        assert sample in found.accounts
        assert found.total_matching < everything.total_matching
    assert not (await service.get_chart_of_accounts(company_id=company, search="%")).accounts
