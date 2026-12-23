"""Compare every report with sums made here, line by line, from the raw ledger.

Runs only against a dedicated test database; see the README. Reads only.
"""

import os
from collections.abc import AsyncIterator
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.chat.engine import AnswerEvent, ChatEngine, ToolFinishedEvent
from app.services.accounting_service import EXPENSE_TYPES, AccountingService
from app.services.base import RESTARTING_TYPES, OdooQueries
from app.services.invoice_service import UNPAID, InvoiceService
from app.services.journal_service import JournalService
from app.services.odoo_client import OdooClient
from app.services.report_service import ReportService
from tests.conftest import make_settings
from tests.unit.scripted import ScriptedProvider, connect_to

URL, KEY = os.environ.get("ODOO_TEST_URL"), os.environ.get("ODOO_TEST_API_KEY")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (URL and KEY), reason="ODOO_TEST_* not set"),
]

Line = dict[str, Any]


@pytest.fixture
async def odoo() -> AsyncIterator[OdooClient]:
    settings = make_settings(
        odoo_url=URL, odoo_database=os.environ.get("ODOO_TEST_DATABASE"), odoo_api_key=KEY
    )
    async with OdooClient(settings) as client:
        yield client


@pytest.fixture
async def ledger(odoo: OdooClient) -> list[Line]:
    """Every posted line, each with its account type and code."""
    accounts = await odoo.call(
        "account.account",
        "search_read",
        domain=[],
        fields=["code", "account_type"],
        context={"active_test": False},
    )
    by_id = {a["id"]: a for a in accounts}
    lines = await odoo.call(
        "account.move.line",
        "search_read",
        domain=[["parent_state", "=", "posted"], ["account_id", "!=", False]],
        fields=["date", "account_id", "partner_id", "debit", "credit"],
        order="date, id",
    )
    for line in lines:
        account = by_id[line["account_id"][0]]
        line["type"], line["code"] = account["account_type"], account["code"]
        line["day"] = date.fromisoformat(line["date"])
        line["net"] = Decimal(line["debit"]) - Decimal(line["credit"])
    assert lines
    return list(lines)


def net(lines: list[Line]) -> Decimal:
    return sum((line["net"] for line in lines), Decimal(0)).quantize(Decimal("0.01"))


async def periods(odoo: OdooClient) -> list[tuple[date, date, date]]:
    """(start, end, fiscal year start): the year to date, one month, and across a year end."""
    queries = OdooQueries(odoo)
    company, today = await queries.company(None), await queries.today()
    this_year = company.fiscal_year_start(today)
    month = today.replace(day=1)
    crossing = this_year - timedelta(days=40)
    return [
        (start, today, company.fiscal_year_start(start)) for start in (this_year, month, crossing)
    ]


async def test_trial_balance(odoo: OdooClient, ledger: list[Line]) -> None:
    for start, end, year_start in await periods(odoo):
        report = await ReportService(odoo).get_trial_balance(date_from=start, date_to=end)
        assert report.is_balanced, report.notes
        rows = {row.account.code: row for row in report.rows}
        prior = Decimal(0)
        for code in {line["code"] for line in ledger}:
            mine = [line for line in ledger if line["code"] == code]
            before = [line for line in mine if line["day"] < start]
            if mine[0]["type"] in RESTARTING_TYPES:
                prior += net([line for line in before if line["day"] < year_start])
                before = [line for line in before if line["day"] >= year_start]
            inside = [line for line in mine if start <= line["day"] <= end]
            row = rows.get(code)
            opening, closing = (row.opening_balance, row.closing_balance) if row else (0, 0)
            assert (code, opening, closing) == (code, net(before), net(before + inside))
        assert report.undistributed_prior_earnings == prior


async def test_profit_and_loss_and_balance_sheet(odoo: OdooClient, ledger: list[Line]) -> None:
    for start, end, _ in await periods(odoo):
        report = await ReportService(odoo).get_profit_and_loss(date_from=start, date_to=end)
        result = [
            line
            for line in ledger
            if start <= line["day"] <= end and line["type"].startswith(("income", "expense"))
        ]
        assert report.net_profit == -net(result)

        sheet = await ReportService(odoo).get_balance_sheet(date_to=start)
        until = [line for line in ledger if line["day"] <= start]
        assert sheet.is_balanced, sheet.notes
        assert sheet.total_assets == net([x for x in until if x["type"].startswith("asset")])
        assert sheet.total_liabilities == -net(
            [x for x in until if x["type"].startswith("liability")]
        )


async def test_expenses_and_debits_equal_credits(odoo: OdooClient, ledger: list[Line]) -> None:
    service = AccountingService(odoo)
    for start, end, _ in await periods(odoo):
        inside = [line for line in ledger if start <= line["day"] <= end]
        expenses = await service.get_movements(expenses_only=True, date_from=start, date_to=end)
        assert expenses.net_movement == net([x for x in inside if x["type"] in EXPENSE_TYPES])
        for group_by in ("account", "account_type", "journal", "partner"):
            summary = await service.get_movements(group_by=group_by, date_from=start, date_to=end)
            assert summary.total_debit == summary.total_credit
            assert summary.total_debit == sum(Decimal(x["debit"]) for x in inside)


async def test_partner_and_liquidity_balances(odoo: OdooClient, ledger: list[Line]) -> None:
    service = AccountingService(odoo)
    today = await service.today()
    until = [line for line in ledger if line["day"] <= today]
    owed = await service.get_partner_balances(kind="receivable")
    owing = await service.get_partner_balances(kind="payable")
    assert owed.total == net([x for x in until if x["type"] == "asset_receivable"])
    assert owing.total == -net([x for x in until if x["type"] == "liability_payable"])
    for row in owed.rows:
        assert row.balance == net(
            [
                x
                for x in until
                if x["type"] == "asset_receivable"
                and (x["partner_id"][0] if x["partner_id"] else None) == row.partner_id
            ]
        )
    for kind in ("cash", "bank"):
        result = await service.get_liquidity(kind=kind)
        for item in result.rows:
            assert item.balance == net([x for x in until if x["code"] == item.account.code])


async def test_paged_running_balance_ends_at_the_closing_balance(
    odoo: OdooClient, ledger: list[Line]
) -> None:
    code = max({x["code"] for x in ledger}, key=lambda c: sum(x["code"] == c for x in ledger))
    offset, last = 0, None
    while True:
        page = await JournalService(odoo).get_account_transactions(
            account_code=code, limit=4, offset=offset
        )
        last = page.lines[-1].running_balance
        offset += len(page.lines)
        if not page.truncated:
            break
    assert offset == page.summary.line_count
    assert last == page.summary.closing_balance


async def test_unpaid_invoices_agree_with_the_ledger(odoo: OdooClient) -> None:
    """Open invoices equal the residual of their own receivable and payable lines."""
    for kind, account_type, sign in (
        ("customer", "asset_receivable", 1),
        ("vendor", "liability_payable", -1),
    ):
        result = await InvoiceService(odoo).get_invoices(
            kind=kind, payment_statuses=UNPAID, limit=200
        )
        assert not result.truncated
        lines = await odoo.call(
            "account.move.line",
            "search_read",
            domain=[
                ["move_id", "in", [i.id for i in result.invoices]],
                ["account_id.account_type", "=", account_type],
            ],
            fields=["amount_residual"],
        )
        residual = sum((Decimal(x["amount_residual"]) for x in lines), Decimal(0))
        assert result.total_due == sign * residual.quantize(Decimal("0.01"))
        assert result.total_due == sum(i.due_company_currency for i in result.invoices)


async def test_chat_turn_with_real_tool_results(odoo: OdooClient) -> None:
    """Everything but the AI itself: its two replies are scripted."""
    total = (await AccountingService(odoo).get_partner_balances(kind="receivable")).total
    provider = ScriptedProvider([("get_customer_balances", {})], f"They owe {total:,}.")
    events = [e async for e in ChatEngine(provider, connect_to(odoo)).ask([], "Who owes us?")]
    finished = next(e for e in events if isinstance(e, ToolFinishedEvent))
    assert finished.data["total"] == str(total)
    assert isinstance(events[-1], AnswerEvent) and events[-1].unsupported_figures == []
