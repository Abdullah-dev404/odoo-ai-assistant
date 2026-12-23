from datetime import date
from decimal import Decimal

import pytest

from app.services.accounting_service import AccountingService
from app.services.base import fiscal_year_start
from app.services.errors import InvalidRequestError, OdooNotFoundError
from tests.unit.fake_odoo import CASH, MAIN, RENT, fake_odoo, line

DECEMBER = {"date_from": date(2026, 12, 1), "date_to": date(2026, 12, 31)}


@pytest.mark.parametrize(
    ("day", "month", "last_day", "start"),
    [
        (date(2026, 12, 23), 12, 31, date(2026, 1, 1)),
        (date(2026, 12, 23), 6, 30, date(2026, 7, 1)),
        (date(2026, 6, 30), 6, 30, date(2025, 7, 1)),
        (date(2026, 7, 1), 6, 30, date(2026, 7, 1)),
        (date(2024, 2, 29), 2, 28, date(2023, 3, 1)),
        (date(2024, 3, 1), 2, 28, date(2024, 3, 1)),
        (date(2025, 3, 1), 2, 28, date(2025, 3, 1)),
    ],
)
def test_fiscal_year_start(day: date, month: int, last_day: int, start: date) -> None:
    assert fiscal_year_start(day, month, last_day) == start


async def test_balance_sheet_account_carries_its_whole_history() -> None:
    lines = [
        line(CASH["id"], "2020-01-01", debit="1000"),
        line(CASH["id"], "2026-11-30", credit="250.50"),
        line(CASH["id"], "2026-12-01", debit="100.10"),
        line(CASH["id"], "2026-12-31", credit="0.20"),
        line(CASH["id"], "2027-01-01", debit="999"),
        line(CASH["id"], "2026-12-10", debit="777", parent_state="draft"),
        line(CASH["id"], "2026-12-10", debit="888", parent_state="cancel"),
        line(CASH["id"], "2026-12-10", debit="666", company_id=[2, "Other"]),
        line(RENT["id"], "2026-12-10", debit="555"),
    ]
    async with fake_odoo(lines) as odoo:
        result = await AccountingService(odoo).get_account_balance(account_code="1010", **DECEMBER)
    assert result.opening_balance == Decimal("749.50")
    assert result.total_debit == Decimal("100.10")
    assert result.total_credit == Decimal("0.20")
    assert result.net_movement == Decimal("99.90")
    assert result.closing_balance == Decimal("849.40")
    assert result.line_count == 2
    assert result.scope.entries == "posted only"
    assert result.scope.company.currency == "PKR"


async def test_drafts_count_only_on_request_and_cancelled_never() -> None:
    lines = [
        line(CASH["id"], "2026-12-10", debit="5", parent_state="draft"),
        line(CASH["id"], "2026-12-10", debit="9", parent_state="cancel"),
    ]
    async with fake_odoo(lines) as odoo:
        service = AccountingService(odoo)
        posted = await service.get_account_balance(account_id=10, **DECEMBER)
        both = await service.get_account_balance(account_id=10, include_draft=True, **DECEMBER)
    assert (posted.total_debit, both.total_debit) == (Decimal("0.00"), Decimal("5.00"))
    assert both.scope.entries == "posted and draft"


async def test_expense_account_restarts_each_fiscal_year() -> None:
    lines = [
        line(RENT["id"], "2026-06-30", debit="1000"),  # previous fiscal year
        line(RENT["id"], "2026-07-01", debit="200"),
        line(RENT["id"], "2026-12-05", debit="50"),
    ]
    async with fake_odoo(lines) as odoo:
        result = await AccountingService(odoo).get_account_balance(account_id=20, **DECEMBER)
    assert result.opening_balance == Decimal("200.00")
    assert result.closing_balance == Decimal("250.00")
    assert "2026-07-01" in result.notes[0]


async def test_period_defaults_to_the_fiscal_year() -> None:
    async with fake_odoo([]) as odoo:
        result = await AccountingService(odoo).get_account_balance(
            account_id=10, date_to=date(2026, 12, 23)
        )
    assert result.scope.date_from == date(2026, 7, 1)
    assert result.closing_balance == Decimal("0.00")


async def test_bad_requests_are_refused() -> None:
    async with fake_odoo([]) as odoo:
        service = AccountingService(odoo)
        with pytest.raises(InvalidRequestError, match="either"):
            await service.get_account_balance()
        with pytest.raises(InvalidRequestError, match="after"):
            await service.get_account_balance(
                account_id=10, date_from=date(2026, 2, 1), date_to=date(2026, 1, 1)
            )
        with pytest.raises(OdooNotFoundError, match="code 9999"):
            await service.get_account_balance(account_code="9999")


async def test_several_companies_are_never_guessed() -> None:
    async with fake_odoo([], [MAIN, MAIN | {"id": 2, "name": "Second Co"}]) as odoo:
        service = AccountingService(odoo)
        with pytest.raises(InvalidRequestError, match=r"Second Co \(company_id 2\)"):
            await service.get_account_balance(account_id=10)
        with pytest.raises(InvalidRequestError, match="Unknown company_id"):
            await service.get_account_balance(account_id=10, company_id=3)
