"""Account balances and movements. Odoo sums the lines; Python only combines the totals."""

import asyncio
from datetime import date
from decimal import Decimal
from typing import Literal

from app.schemas.accounting import (
    Account,
    AccountBalance,
    ChartOfAccounts,
    LiquidityBalance,
    LiquidityRow,
    MovementRow,
    MovementSummary,
    PartnerBalance,
    PartnerBalances,
)
from app.services.base import (
    RESTARTING_TYPES,
    CompanyContext,
    Domain,
    OdooQueries,
    Row,
    date_domain,
    escape_like,
    states,
    total,
)
from app.services.errors import InvalidRequestError

LINE = "account.move.line"
SUMS = ("debit:sum", "credit:sum", "__count")
ACCOUNT_FIELDS = ("code", "name", "account_type")
EXPENSE_TYPES = ("expense", "expense_other", "expense_depreciation", "expense_direct_cost")

ACCOUNT_TYPE_NAMES = {
    "asset_receivable": "Receivable",
    "asset_cash": "Bank and Cash",
    "asset_current": "Current Assets",
    "asset_non_current": "Non-current Assets",
    "asset_prepayments": "Prepayments",
    "asset_fixed": "Fixed Assets",
    "liability_payable": "Payable",
    "liability_credit_card": "Credit Card",
    "liability_current": "Current Liabilities",
    "liability_non_current": "Non-current Liabilities",
    "equity": "Equity",
    "equity_unaffected": "Current Year Earnings",
    "equity_retained": "Retained Earnings",
    "income": "Income",
    "income_other": "Other Income",
    "expense": "Expenses",
    "expense_other": "Other Expenses",
    "expense_depreciation": "Depreciation",
    "expense_direct_cost": "Cost of Revenue",
    "off_balance": "Off-Balance Sheet",
}

GroupBy = Literal["account", "account_type", "journal", "partner"]
GROUP_FIELDS: dict[str, str] = {
    "account": "account_id",
    "account_type": "account_id.account_type",
    "journal": "journal_id",
    "partner": "partner_id",
}


def account_info(row: Row) -> Account:
    return Account(
        id=row["id"],
        code=row["code"] or "",
        name=row["name"],
        account_type=row["account_type"],
    )


def ledger_domain(company: CompanyContext, include_draft: bool) -> Domain:
    return [
        ["company_id", "=", company.id],
        ["parent_state", "in", states(include_draft)],
        ["account_id", "!=", False],  # sections and notes are lines without an account
    ]


class AccountingService(OdooQueries):
    async def get_chart_of_accounts(
        self,
        *,
        company_id: int | None = None,
        search: str | None = None,
        account_type: str | None = None,
        limit: int = 200,
    ) -> ChartOfAccounts:
        company = await self.company(company_id)
        domain: Domain = [["company_ids", "in", [company.id]], ["active", "=", True]]
        if account_type:
            domain.append(["account_type", "=", account_type])
        if search:
            term = escape_like(search)
            domain += ["|", ["code", "=like", f"{term}%"], ["name", "ilike", term]]
        rows = await self.read(
            company, "account.account", domain, ACCOUNT_FIELDS, order="code, id", limit=limit + 1
        )
        matching = len(rows)
        if matching > limit:
            matching = await self.count(company, "account.account", domain)
        return ChartOfAccounts(
            company=company.info,
            accounts=[account_info(row) for row in rows[:limit]],
            total_matching=matching,
            truncated=matching > limit,
        )

    async def account(
        self, company: CompanyContext, account_id: int | None, code: str | None
    ) -> Account:
        if (account_id is None) == (code is None):
            raise InvalidRequestError("Give either account_id or account_code, not both.")
        match = ["id", "=", account_id] if code is None else ["code", "=", code]
        what = f"account with ID {account_id}" if code is None else f"account with code {code}"
        row = await self.one(
            company,
            "account.account",
            [match, ["company_ids", "in", [company.id]]],
            ACCOUNT_FIELDS,
            what,
        )
        return account_info(row)

    async def get_account_balance(
        self,
        *,
        account_id: int | None = None,
        account_code: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        company_id: int | None = None,
        include_draft: bool = False,
    ) -> AccountBalance:
        company = await self.company(company_id)
        account = await self.account(company, account_id, account_code)
        start, end = await self.period(company, date_from, date_to)
        return await self.balance(company, account, start, end, include_draft)

    async def balance(
        self, company: CompanyContext, account: Account, start: date, end: date, include_draft: bool
    ) -> AccountBalance:
        base = [*ledger_domain(company, include_draft), ["account_id", "=", account.id]]
        before = [*base, ["date", "<", start.isoformat()]]
        notes = []
        if account.account_type in RESTARTING_TYPES:
            year_start = company.fiscal_year_start(start)
            before.append(["date", ">=", year_start.isoformat()])
            notes.append(
                "This account restarts each fiscal year: the opening balance covers only "
                f"entries from {year_start} up to the start of the period."
            )
        (opening_row,), (row,) = await asyncio.gather(
            self.group(company, LINE, before, SUMS),
            self.group(company, LINE, [*base, *date_domain("date", start, end)], SUMS),
        )
        opening = company.money(opening_row["debit:sum"]) - company.money(opening_row["credit:sum"])
        debit, credit = company.money(row["debit:sum"]), company.money(row["credit:sum"])
        return AccountBalance(
            scope=company.scope(start, end, include_draft),
            account=account,
            opening_balance=opening,
            total_debit=debit,
            total_credit=credit,
            net_movement=debit - credit,
            closing_balance=opening + debit - credit,
            line_count=row["__count"],
            notes=notes,
        )

    async def get_movements(
        self,
        *,
        group_by: GroupBy = "account",
        date_from: date | None = None,
        date_to: date | None = None,
        company_id: int | None = None,
        journal_id: int | None = None,
        account_id: int | None = None,
        account_code: str | None = None,
        include_draft: bool = False,
        limit: int = 100,
        expenses_only: bool = False,
    ) -> MovementSummary:
        company = await self.company(company_id)
        start, end = await self.period(company, date_from, date_to)
        domain = [
            *ledger_domain(company, include_draft),
            *date_domain("date", start, end),
            *await self.journal_domain(company, journal_id),
        ]
        if account_id is not None or account_code is not None:
            account = await self.account(company, account_id, account_code)
            domain.append(["account_id", "=", account.id])
        if expenses_only:
            domain.append(["account_id.account_type", "in", list(EXPENSE_TYPES)])

        field = GROUP_FIELDS[group_by]
        rows = []
        for group in await self.group(company, LINE, domain, SUMS, [field]):
            key = group[field]
            if isinstance(key, list):
                key_id, name = key
            elif key:
                key_id, name = key, ACCOUNT_TYPE_NAMES.get(key, key)
            else:
                key_id, name = None, f"No {group_by}"
            debit, credit = company.money(group["debit:sum"]), company.money(group["credit:sum"])
            rows.append(
                MovementRow(
                    id=key_id,
                    name=name,
                    debit=debit,
                    credit=credit,
                    net=debit - credit,
                    line_count=group["__count"],
                )
            )
        if expenses_only:
            rows.sort(key=lambda r: r.net, reverse=True)
        debit, credit = total(r.debit for r in rows), total(r.credit for r in rows)
        return MovementSummary(
            scope=company.scope(start, end, include_draft),
            grouped_by=group_by,
            rows=rows[:limit],
            total_debit=company.money(debit),
            total_credit=company.money(credit),
            net_movement=company.money(debit - credit),
            truncated=len(rows) > limit,
            notes=["The net movement is the expense for the period, after refunds."]
            if expenses_only
            else ["Movements of the period only; opening balances are not included."],
        )

    async def get_liquidity(
        self,
        *,
        kind: Literal["cash", "bank"],
        date_to: date | None = None,
        company_id: int | None = None,
        include_draft: bool = False,
    ) -> LiquidityBalance:
        company = await self.company(company_id)
        as_of = date_to or await self.today()
        journals = await self.read(
            company,
            "account.journal",
            [["type", "in", ["cash", "bank"]], ["company_id", "=", company.id]],
            ["name", "type", "default_account_id"],
        )
        names: dict[int, list[str]] = {}
        for journal in journals:
            if journal["type"] == kind and journal["default_account_id"]:
                names.setdefault(journal["default_account_id"][0], []).append(journal["name"])
        linked = {j["default_account_id"][0] for j in journals if j["default_account_id"]}

        accounts, sums = await asyncio.gather(
            self.read(
                company,
                "account.account",
                [
                    ["company_ids", "in", [company.id]],
                    "|",
                    ["id", "in", sorted(names)],
                    ["account_type", "=", "asset_cash"],
                ],
                ACCOUNT_FIELDS,
                order="code, id",
            ),
            self.group(
                company,
                LINE,
                [
                    *ledger_domain(company, include_draft),
                    ["date", "<=", as_of.isoformat()],
                    "|",
                    ["account_id", "in", sorted(names)],
                    ["account_id.account_type", "=", "asset_cash"],
                ],
                ["balance:sum", "amount_currency:sum"],
                ["account_id", "currency_id"],
            ),
        )
        rows, notes = [], []
        for record in accounts:
            mine = [s for s in sums if s["account_id"][0] == record["id"]]
            balance = total(company.money(s["balance:sum"]) for s in mine)
            if record["id"] not in names:
                if record["id"] not in linked and balance:
                    notes.append(
                        f"Not included: {record['code']} {record['name']} ({balance}), a Bank and "
                        "Cash account that no cash or bank journal uses."
                    )
                continue
            row = LiquidityRow(
                account=account_info(record),
                journals=names[record["id"]],
                balance=company.money(balance),
            )
            # A foreign balance is meaningful only if the whole account is in that currency.
            if len(mine) == 1 and mine[0]["currency_id"][0] != company.currency_id:
                currency_id, row.foreign_currency = mine[0]["currency_id"]
                row.foreign_balance = company.money(mine[0]["amount_currency:sum"], currency_id)
            rows.append(row)
        notes.append(
            "This is the balance in the books. Payments not yet matched with a bank statement "
            "can sit in outstanding accounts, so the bank's own figure may differ."
            if kind == "bank"
            else "This is the balance in the books, not a physical cash count."
        )
        return LiquidityBalance(
            scope=company.scope(None, as_of, include_draft),
            kind=kind,
            rows=rows,
            total=company.money(total(r.balance for r in rows)),
            notes=notes,
        )

    async def get_partner_balances(
        self,
        *,
        kind: Literal["receivable", "payable"],
        date_to: date | None = None,
        company_id: int | None = None,
        limit: int = 50,
    ) -> PartnerBalances:
        company = await self.company(company_id)
        as_of = date_to or await self.today()
        account_type = "asset_receivable" if kind == "receivable" else "liability_payable"
        sign = Decimal(1 if kind == "receivable" else -1)
        groups = await self.group(
            company,
            LINE,
            [
                *ledger_domain(company, False),
                ["date", "<=", as_of.isoformat()],
                ["account_id.account_type", "=", account_type],
            ],
            ["balance:sum"],
            ["partner_id"],
        )
        rows = [
            PartnerBalance(
                partner_id=g["partner_id"][0] if g["partner_id"] else None,
                partner=g["partner_id"][1] if g["partner_id"] else "No partner",
                balance=sign * company.money(g["balance:sum"]),
            )
            for g in groups
        ]
        rows = sorted((r for r in rows if r.balance), key=lambda r: r.balance, reverse=True)
        return PartnerBalances(
            scope=company.scope(None, as_of, False),
            kind=kind,
            rows=rows[:limit],
            total=company.money(total(r.balance for r in rows)),
            truncated=len(rows) > limit,
            notes=["Net of payments, credit notes and advances recorded up to this date."],
        )
