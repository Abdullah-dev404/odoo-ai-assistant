"""The fiscal year ends on 30 June: periods below cross it on purpose."""

from datetime import date
from decimal import Decimal

from app.services.accounting_service import AccountingService
from app.services.journal_service import JournalService
from app.services.report_service import ReportService
from tests.unit.fake_odoo import (
    BANK,
    CAPITAL,
    CASH,
    PAYABLE,
    RECEIVABLE,
    RENT,
    SALES,
    fake_odoo,
    line,
)
from tests.unit.fake_odoo import entry as pair

LINES = [
    *pair("2025-01-10", CASH["id"], CAPITAL["id"], "10000"),
    *pair("2025-08-01", RECEIVABLE["id"], SALES["id"], "3000"),  # fiscal year 2025/26
    *pair("2026-05-01", RENT["id"], CASH["id"], "1000"),
    *pair("2026-07-15", RECEIVABLE["id"], SALES["id"], "500.25"),  # fiscal year 2026/27
    *pair("2026-12-02", RENT["id"], PAYABLE["id"], "200.10"),
    *pair("2026-12-20", CASH["id"], RECEIVABLE["id"], "3000"),
]
DECEMBER = {"date_from": date(2026, 12, 1), "date_to": date(2026, 12, 31)}


async def test_trial_balance_moves_old_profit_out_of_income_accounts() -> None:
    async with fake_odoo(LINES) as odoo:
        report = await ReportService(odoo).get_trial_balance(**DECEMBER)
    rows = {row.account.code: row for row in report.rows}
    assert rows["1010"].opening_balance == Decimal("9000.00")
    assert rows["1010"].closing_balance == Decimal("12000.00")
    assert rows["4000"].opening_balance == Decimal("-500.25")  # this fiscal year only
    assert rows["5010"].opening_balance == Decimal("0.00")
    assert rows["5010"].debit == Decimal("200.10")
    assert report.undistributed_prior_earnings == Decimal("-2000.00")
    assert report.total_debit == report.total_credit == Decimal("3200.10")
    assert report.total_opening == report.total_closing == 0
    assert report.is_balanced


async def test_profit_and_loss() -> None:
    async with fake_odoo(LINES) as odoo:
        report = await ReportService(odoo).get_profit_and_loss(date_to=date(2026, 12, 31))
    assert report.scope.date_from == date(2026, 7, 1)
    assert report.revenue.total == Decimal("500.25")
    assert report.operating_expenses.total == Decimal("200.10")
    assert report.net_profit == Decimal("300.15")


async def test_balance_sheet_splits_current_and_previous_earnings() -> None:
    async with fake_odoo(LINES) as odoo:
        report = await ReportService(odoo).get_balance_sheet(date_to=date(2026, 12, 31))
    assert report.total_assets == Decimal("12500.25")
    assert report.total_liabilities == Decimal("200.10")
    equity = [(item.name, item.amount) for item in report.equity.lines]
    assert equity == [
        ("Capital", Decimal("10000.00")),
        ("Current year earnings (since 2026-07-01)", Decimal("300.15")),
        ("Undistributed earnings of previous years", Decimal("2000.00")),
    ]
    assert report.is_balanced


async def test_an_incomplete_ledger_is_flagged_not_hidden() -> None:
    async with fake_odoo([line(CASH["id"], "2026-12-05", debit="1")]) as odoo:
        service = ReportService(odoo)
        trial = await service.get_trial_balance(**DECEMBER)
        sheet = await service.get_balance_sheet(date_to=date(2026, 12, 31))
    for report in (trial, sheet):
        assert not report.is_balanced
        assert report.notes[0].startswith("WARNING")


async def test_running_balance_continues_across_pages() -> None:
    lines = [line(CASH["id"], f"2026-12-{day:02}", debit="10") for day in (1, 1, 2, 3)]
    lines.append(line(CASH["id"], "2026-11-01", debit="5"))
    async with fake_odoo(lines) as odoo:
        service = JournalService(odoo)
        first = await service.get_account_transactions(account_id=10, limit=2, **DECEMBER)
        second = await service.get_account_transactions(
            account_id=10, limit=2, offset=2, **DECEMBER
        )
    assert [item.running_balance for item in first.lines] == [15, 25]
    assert [item.running_balance for item in second.lines] == [35, 45]
    assert (first.truncated, second.truncated) == (True, False)
    assert second.lines[-1].running_balance == second.summary.closing_balance


async def test_general_ledger_totals_survive_truncation() -> None:
    async with fake_odoo(LINES) as odoo:
        ledger = await JournalService(odoo).get_general_ledger(line_limit=1, **DECEMBER)
    assert ledger.lines_truncated
    assert sum(len(a.lines) for a in ledger.accounts) == 1
    assert sum(a.summary.debit for a in ledger.accounts) == Decimal("3200.10")


async def test_expense_summary_is_net_and_sorted() -> None:
    lines = [
        line(RENT["id"], "2026-12-01", debit="100", partner_id=[1, "A"]),
        line(RENT["id"], "2026-12-02", credit="30", partner_id=[1, "A"]),
        line(RENT["id"], "2026-12-03", debit="80"),
        line(CASH["id"], "2026-12-03", credit="80"),
    ]
    async with fake_odoo(lines) as odoo:
        result = await AccountingService(odoo).get_movements(
            group_by="partner", expenses_only=True, **DECEMBER
        )
    assert [(r.name, r.net) for r in result.rows] == [("No partner", 80), ("A", 70)]
    assert result.net_movement == Decimal("150.00")


async def test_cash_and_bank_follow_the_journals() -> None:
    journal = {"company_id": [1, "Main Co"]}
    journals = [
        journal | {"id": 1, "name": "Till", "type": "cash", "default_account_id": [10, "Cash"]},
        journal | {"id": 2, "name": "HBL", "type": "bank", "default_account_id": [11, "Bank"]},
    ]
    usd = {"currency_id": [2, "USD"], "amount_currency": Decimal("10")}
    lines = [
        line(CASH["id"], "2026-01-01", debit="50"),
        line(BANK["id"], "2026-01-01", debit="2800", **usd),
    ]
    async with fake_odoo(lines, account_journal=journals) as odoo:
        service = AccountingService(odoo)
        cash = await service.get_liquidity(kind="cash", date_to=date(2026, 12, 31))
        bank = await service.get_liquidity(kind="bank", date_to=date(2026, 12, 31))
    assert (cash.total, bank.total) == (Decimal("50.00"), Decimal("2800.00"))
    assert (bank.rows[0].foreign_currency, bank.rows[0].foreign_balance) == ("USD", Decimal(10))


async def test_cash_account_without_a_journal_is_mentioned() -> None:
    async with fake_odoo([line(CASH["id"], "2026-01-01", debit="50")]) as odoo:
        cash = await AccountingService(odoo).get_liquidity(kind="cash")
    assert cash.total == 0
    assert "Not included: 1010 Cash (50.00)" in cash.notes[0]


async def test_partner_balances_are_positive_when_owed() -> None:
    acme = {"partner_id": [5, "ACME"]}
    lines = [
        line(PAYABLE["id"], "2026-12-01", credit="70", **acme),
        line(RECEIVABLE["id"], "2026-12-01", debit="90", **acme),
        line(RECEIVABLE["id"], "2026-12-02", credit="90", **acme),
    ]
    async with fake_odoo(lines) as odoo:
        service = AccountingService(odoo)
        payable = await service.get_partner_balances(kind="payable", date_to=date(2026, 12, 31))
        receivable = await service.get_partner_balances(
            kind="receivable", date_to=date(2026, 12, 31)
        )
    assert [(r.partner, r.balance) for r in payable.rows] == [("ACME", Decimal("70.00"))]
    assert receivable.rows == [] and receivable.total == 0
