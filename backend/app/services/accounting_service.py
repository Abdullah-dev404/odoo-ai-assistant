"""Read-only accounting queries. Odoo sums the lines; this module only combines the totals."""

from calendar import monthrange
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.schemas.accounting import (
    Account,
    AccountBalance,
    ChartOfAccounts,
    Company,
    ReportScope,
)
from app.services.errors import InvalidRequestError, OdooNotFoundError
from app.services.odoo_client import OdooClient

Domain = list[Any]


def fiscal_year_start(day: date, last_month: int, last_day: int) -> date:
    """First day of the fiscal year containing `day`, given the company's year end."""

    def year_end(year: int) -> date:
        month_length = monthrange(year, last_month)[1]
        # Odoo treats a February 28 year end as the last day of February in leap years.
        end = month_length if last_month == 2 and last_day == 28 else min(last_day, month_length)
        return date(year, last_month, end)

    end = year_end(day.year)
    return (end if day > end else year_end(day.year - 1)) + timedelta(days=1)


class AccountingService:
    def __init__(self, odoo: OdooClient) -> None:
        self._odoo = odoo

    async def _company(self, company_id: int | None) -> dict[str, Any]:
        """The requested company, or the only one. Never guesses between several."""
        companies = await self._odoo.call(
            "res.company",
            "search_read",
            domain=[],
            fields=["name", "currency_id", "fiscalyear_last_month", "fiscalyear_last_day"],
            order="id",
        )
        if company_id is None and len(companies) == 1:
            return dict(companies[0])
        for company in companies:
            if company["id"] == company_id:
                return dict(company)
        choices = ", ".join(f"{c['name']} (company_id {c['id']})" for c in companies)
        problem = "Several companies are available" if company_id is None else "Unknown company_id"
        raise InvalidRequestError(f"{problem}. Choose one of: {choices}.")

    async def _today(self) -> date:
        """Today in the Odoo user's time zone, which can differ from the server's date."""
        name = (await self._odoo.call("res.users", "context_get")).get("tz") or "UTC"
        try:
            return datetime.now(ZoneInfo(name)).date()
        except ZoneInfoNotFoundError:
            return datetime.now(ZoneInfo("UTC")).date()

    async def get_chart_of_accounts(
        self,
        *,
        company_id: int | None = None,
        search: str | None = None,
        account_type: str | None = None,
        limit: int = 200,
    ) -> ChartOfAccounts:
        company = await self._company(company_id)
        context = {"allowed_company_ids": [company["id"]]}
        domain: Domain = [["company_ids", "in", [company["id"]]]]
        if account_type:
            domain.append(["account_type", "=", account_type])
        if search:
            domain += [
                "|",
                ["code", "=like", f"{_escape_like(search)}%"],
                ["name", "ilike", _escape_like(search)],
            ]
        rows = await self._odoo.call(
            "account.account",
            "search_read",
            domain=domain,
            fields=["code", "name", "account_type"],
            order="code, id",
            limit=limit,
            context=context,
        )
        total = await self._odoo.call(
            "account.account", "search_count", domain=domain, context=context
        )
        return ChartOfAccounts(
            company=_company_info(company),
            accounts=[_account_info(row) for row in rows],
            total_matching=total,
            truncated=total > len(rows),
        )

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
        if (account_id is None) == (account_code is None):
            raise InvalidRequestError("Give either account_id or account_code, not both.")
        company = await self._company(company_id)
        account = await self._account(company["id"], account_id, account_code)

        year_end = int(company["fiscalyear_last_month"]), int(company["fiscalyear_last_day"])
        date_to = date_to or await self._today()
        date_from = date_from or fiscal_year_start(date_to, *year_end)
        if date_from > date_to:
            raise InvalidRequestError(f"date_from {date_from} is after date_to {date_to}.")

        base: Domain = [
            ["account_id", "=", account["id"]],
            ["company_id", "=", company["id"]],
            ["parent_state", "in", ["posted", "draft"] if include_draft else ["posted"]],
        ]
        opening: Domain = [*base, ["date", "<", date_from.isoformat()]]
        year_start = fiscal_year_start(date_from, *year_end)
        carries_forward = account["include_initial_balance"]
        if not carries_forward:
            opening.append(["date", ">=", year_start.isoformat()])
        period: Domain = [
            *base,
            ["date", ">=", date_from.isoformat()],
            ["date", "<=", date_to.isoformat()],
        ]

        rounding = await self._rounding(company["currency_id"][0])
        opening_totals = await self._totals(opening, company["id"], rounding)
        totals = await self._totals(period, company["id"], rounding)
        net = totals["debit"] - totals["credit"]

        notes = []
        if not carries_forward:
            notes.append(
                "Income and expense accounts restart each fiscal year: the opening balance "
                f"covers only entries from {year_start} up to the start of the period."
            )
        return AccountBalance(
            scope=ReportScope(
                company=_company_info(company),
                date_from=date_from,
                date_to=date_to,
                entries="posted and draft" if include_draft else "posted only",
            ),
            account=_account_info(account),
            opening_balance=opening_totals["debit"] - opening_totals["credit"],
            total_debit=totals["debit"],
            total_credit=totals["credit"],
            net_movement=net,
            closing_balance=opening_totals["debit"] - opening_totals["credit"] + net,
            line_count=totals["count"],
            notes=notes,
        )

    async def _account(
        self, company_id: int, account_id: int | None, code: str | None
    ) -> dict[str, Any]:
        match = ["id", "=", account_id] if code is None else ["code", "=", code]
        rows: Sequence[dict[str, Any]] = await self._odoo.call(
            "account.account",
            "search_read",
            domain=[match, ["company_ids", "in", [company_id]]],
            fields=["code", "name", "account_type", "include_initial_balance"],
            context={"allowed_company_ids": [company_id], "active_test": False},
        )
        if len(rows) != 1:
            wanted = f"ID {account_id}" if code is None else f"code {code}"
            found = "No account" if not rows else "More than one account"
            raise OdooNotFoundError(f"{found} with {wanted} exists in this company.")
        return rows[0]

    async def _rounding(self, currency_id: int) -> Decimal:
        rows = await self._odoo.call(
            "res.currency",
            "search_read",
            domain=[["id", "=", currency_id]],
            fields=["decimal_places"],
            context={"active_test": False},
        )
        return Decimal(1).scaleb(-int(rows[0]["decimal_places"]))

    async def _totals(self, domain: Domain, company_id: int, rounding: Decimal) -> dict[str, Any]:
        row = (
            await self._odoo.call(
                "account.move.line",
                "formatted_read_group",
                domain=domain,
                aggregates=["debit:sum", "credit:sum", "__count"],
                context={"allowed_company_ids": [company_id]},
            )
        )[0]
        # Odoo answers `false`, not 0, when there are no lines to sum.
        return {
            "debit": Decimal(row["debit:sum"] or 0).quantize(rounding),
            "credit": Decimal(row["credit:sum"] or 0).quantize(rounding),
            "count": row["__count"],
        }


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")


def _company_info(row: dict[str, Any]) -> Company:
    return Company(id=row["id"], name=row["name"], currency=row["currency_id"][1])


def _account_info(row: dict[str, Any]) -> Account:
    return Account(
        id=row["id"],
        code=row["code"] or "",
        name=row["name"],
        account_type=row["account_type"],
    )
