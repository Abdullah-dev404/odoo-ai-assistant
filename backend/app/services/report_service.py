"""Trial balance, profit and loss, and balance sheet, built from Odoo's own ledger totals."""

import asyncio
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from app.schemas.accounting import (
    Account,
    BalanceSheet,
    ProfitAndLoss,
    StatementLine,
    StatementSection,
    TrialBalance,
    TrialBalanceRow,
)
from app.services.accounting_service import (
    ACCOUNT_FIELDS,
    LINE,
    account_info,
    ledger_domain,
)
from app.services.base import (
    PROFIT_AND_LOSS_TYPES,
    RESTARTING_TYPES,
    ZERO,
    CompanyContext,
    Domain,
    OdooQueries,
    date_domain,
    total,
)

CALCULATED = (
    "Calculated by this assistant from Odoo's ledger totals, not by Odoo's report engine. "
    "Customised Odoo report layouts are not reflected."
)
OUT_OF_BALANCE = (
    "WARNING: this report does not balance. The integration user may not see every entry, or "
    "entries changed while it was being prepared. Do not rely on it."
)

ASSET_SECTIONS = {
    "Bank and Cash": ["asset_cash"],
    "Receivables": ["asset_receivable"],
    "Current Assets": ["asset_current"],
    "Prepayments": ["asset_prepayments"],
    "Fixed Assets": ["asset_fixed"],
    "Non-current Assets": ["asset_non_current"],
}
LIABILITY_SECTIONS = {
    "Payables": ["liability_payable"],
    "Credit Cards": ["liability_credit_card"],
    "Current Liabilities": ["liability_current"],
    "Non-current Liabilities": ["liability_non_current"],
}

Balances = dict[int, Decimal]


class ReportService(OdooQueries):
    async def _by_account(self, company: CompanyContext, domain: Domain) -> Balances:
        groups = await self.group(company, LINE, domain, ["balance:sum"], ["account_id"])
        return {g["account_id"][0]: company.money(g["balance:sum"]) for g in groups}

    async def _sum(self, company: CompanyContext, domain: Domain) -> Decimal:
        (row,) = await self.group(company, LINE, domain, ["balance:sum"])
        return company.money(row["balance:sum"])

    async def _accounts(self, company: CompanyContext, ids: set[int]) -> list[Account]:
        rows = await self.read(
            company,
            "account.account",
            [["id", "in", sorted(ids)]],
            ACCOUNT_FIELDS,
            order="code, id",
        )
        return [account_info(row) for row in rows]

    async def get_trial_balance(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        company_id: int | None = None,
        include_draft: bool = False,
    ) -> TrialBalance:
        company = await self.company(company_id)
        start, end = await self.period(company, date_from, date_to)
        return await self.trial_balance(company, start, end, include_draft)

    async def trial_balance(
        self, company: CompanyContext, start: date, end: date, include_draft: bool
    ) -> TrialBalance:
        base = ledger_domain(company, include_draft)
        year_start = company.fiscal_year_start(start).isoformat()
        restarting = ["account_id.account_type", "in", list(RESTARTING_TYPES)]
        carried = ["account_id.account_type", "not in", list(RESTARTING_TYPES)]
        before = ["date", "<", start.isoformat()]

        opening, opening_year, prior, period = await asyncio.gather(
            self._by_account(company, [*base, carried, before]),
            self._by_account(company, [*base, restarting, before, ["date", ">=", year_start]]),
            self._sum(company, [*base, restarting, ["date", "<", year_start]]),
            self.group(
                company,
                LINE,
                [*base, *date_domain("date", start, end)],
                ["debit:sum", "credit:sum"],
                ["account_id"],
            ),
        )
        opening |= opening_year
        debits = {g["account_id"][0]: company.money(g["debit:sum"]) for g in period}
        credits = {g["account_id"][0]: company.money(g["credit:sum"]) for g in period}
        rows = []
        for account in await self._accounts(company, opening.keys() | debits.keys()):
            first = opening.get(account.id, company.money(0))
            debit = debits.get(account.id, company.money(0))
            credit = credits.get(account.id, company.money(0))
            if first or debit or credit:
                rows.append(
                    TrialBalanceRow(
                        account=account,
                        opening_balance=first,
                        debit=debit,
                        credit=credit,
                        closing_balance=first + debit - credit,
                    )
                )
        total_opening = total(r.opening_balance for r in rows) + prior
        total_debit, total_credit = total(r.debit for r in rows), total(r.credit for r in rows)
        balanced = total_opening == 0 and total_debit == total_credit
        notes = [CALCULATED]
        if prior:
            notes.append(
                "undistributed_prior_earnings is profit (negative) or loss (positive) of earlier "
                "fiscal years not yet moved to an equity account. It is part of the totals."
            )
        if not balanced:
            notes.insert(0, OUT_OF_BALANCE)
        return TrialBalance(
            scope=company.scope(start, end, include_draft),
            rows=rows,
            undistributed_prior_earnings=prior,
            total_opening=company.money(total_opening),
            total_debit=company.money(total_debit),
            total_credit=company.money(total_credit),
            total_closing=company.money(total_opening + total_debit - total_credit),
            is_balanced=balanced,
            notes=notes,
        )

    @staticmethod
    def _section(
        company: CompanyContext,
        name: str,
        types: Sequence[str],
        accounts: list[Account],
        balances: Balances,
        sign: int,
    ) -> StatementSection:
        lines = [
            StatementLine(name=a.name, code=a.code, amount=sign * balances[a.id])
            for a in accounts
            if a.account_type in types and balances[a.id]
        ]
        return StatementSection(
            name=name, lines=lines, total=company.money(total(line.amount for line in lines))
        )

    async def get_profit_and_loss(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        company_id: int | None = None,
        include_draft: bool = False,
    ) -> ProfitAndLoss:
        company = await self.company(company_id)
        start, end = await self.period(company, date_from, date_to)
        balances = await self._by_account(
            company,
            [
                *ledger_domain(company, include_draft),
                *date_domain("date", start, end),
                ["account_id.account_type", "in", list(PROFIT_AND_LOSS_TYPES)],
            ],
        )
        accounts = await self._accounts(company, set(balances))

        def section(name: str, account_type: str, sign: int) -> StatementSection:
            return self._section(company, name, [account_type], accounts, balances, sign)

        revenue = section("Revenue", "income", -1)
        cost = section("Cost of Revenue", "expense_direct_cost", 1)
        operating = section("Operating Expenses", "expense", 1)
        other_income = section("Other Income", "income_other", -1)
        depreciation = section("Depreciation", "expense_depreciation", 1)
        other = section("Other Expenses", "expense_other", 1)
        gross = revenue.total - cost.total
        return ProfitAndLoss(
            scope=company.scope(start, end, include_draft),
            revenue=revenue,
            cost_of_revenue=cost,
            gross_profit=gross,
            operating_expenses=operating,
            other_income=other_income,
            depreciation=depreciation,
            other_expenses=other,
            net_profit=gross
            + other_income.total
            - operating.total
            - depreciation.total
            - other.total,
            notes=[CALCULATED],
        )

    async def get_balance_sheet(
        self,
        *,
        date_to: date | None = None,
        company_id: int | None = None,
        include_draft: bool = False,
    ) -> BalanceSheet:
        company = await self.company(company_id)
        as_of = date_to or await self.today()
        year_start = company.fiscal_year_start(as_of)
        base = [*ledger_domain(company, include_draft), ["date", "<=", as_of.isoformat()]]
        earnings = ["account_id.account_type", "in", list(PROFIT_AND_LOSS_TYPES)]
        balances, current, prior = await asyncio.gather(
            self._by_account(
                company,
                [*base, ["account_id.account_type", "not in", list(PROFIT_AND_LOSS_TYPES)]],
            ),
            self._sum(company, [*base, earnings, ["date", ">=", year_start.isoformat()]]),
            self._sum(company, [*base, earnings, ["date", "<", year_start.isoformat()]]),
        )
        accounts = await self._accounts(company, set(balances))

        def sections(layout: dict[str, list[str]], sign: int) -> list[StatementSection]:
            built = [
                self._section(company, name, types, accounts, balances, sign)
                for name, types in layout.items()
            ]
            return [s for s in built if s.lines]

        assets, liabilities = sections(ASSET_SECTIONS, 1), sections(LIABILITY_SECTIONS, -1)
        equity_types = ["equity", "equity_retained", "equity_unaffected"]
        equity = self._section(company, "Equity", equity_types, accounts, balances, -1)
        for name, amount in (
            (f"Current year earnings (since {year_start})", -current),
            ("Undistributed earnings of previous years", -prior),
        ):
            if amount:
                equity.lines.append(StatementLine(name=name, amount=amount))
        equity.total = company.money(equity.total - current - prior)

        total_assets = company.money(sum((s.total for s in assets), ZERO))
        total_liabilities = company.money(sum((s.total for s in liabilities), ZERO))
        balanced = total_assets == total_liabilities + equity.total
        notes = [CALCULATED]
        if any(a.account_type == "off_balance" and balances[a.id] for a in accounts):
            notes.append("Off-balance-sheet accounts have balances and are not included.")
        if not balanced:
            notes.insert(0, OUT_OF_BALANCE)
        return BalanceSheet(
            scope=company.scope(None, as_of, include_draft),
            assets=assets,
            liabilities=liabilities,
            equity=equity,
            total_assets=total_assets,
            total_liabilities=total_liabilities,
            total_equity=equity.total,
            is_balanced=balanced,
            notes=notes,
        )
