"""Shared rules for every accounting query: company, dates, currency, rounding and sums."""

import asyncio
from calendar import monthrange
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.schemas.accounting import (
    AccountingContext,
    Company,
    CompanyPeriod,
    ReportScope,
)
from app.services.errors import InvalidRequestError, OdooNotFoundError
from app.services.odoo_client import OdooClient

Domain = list[Any]
Row = dict[str, Any]
ZERO = Decimal(0)

# Account types whose balance restarts each fiscal year (Odoo: include_initial_balance = False).
PROFIT_AND_LOSS_TYPES = (
    "income",
    "income_other",
    "expense",
    "expense_other",
    "expense_depreciation",
    "expense_direct_cost",
)
RESTARTING_TYPES = (*PROFIT_AND_LOSS_TYPES, "equity_unaffected")


def _year_end(year: int, last_month: int, last_day: int) -> date:
    month_length = monthrange(year, last_month)[1]
    # Odoo treats a February 28 year end as the last day of February in leap years.
    end = month_length if last_month == 2 and last_day == 28 else min(last_day, month_length)
    return date(year, last_month, end)


def fiscal_year_end(day: date, last_month: int, last_day: int) -> date:
    """Last day of the fiscal year containing `day`, given the company's year end."""
    end = _year_end(day.year, last_month, last_day)
    return end if day <= end else _year_end(day.year + 1, last_month, last_day)


def fiscal_year_start(day: date, last_month: int, last_day: int) -> date:
    end = fiscal_year_end(day, last_month, last_day)
    return _year_end(end.year - 1, last_month, last_day) + timedelta(days=1)


def escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")


def name_of(many2one: Any) -> str | None:
    """Odoo sends many2one values as [id, name], or false when empty."""
    return str(many2one[1]) if many2one else None


def id_of(many2one: Any) -> int | None:
    return int(many2one[0]) if many2one else None


def text(value: Any) -> str | None:
    return str(value) if value else None


def day(value: Any) -> date | None:
    return date.fromisoformat(value) if value else None


def states(include_draft: bool) -> list[str]:
    return ["posted", "draft"] if include_draft else ["posted"]


def total(values: Iterable[Decimal]) -> Decimal:
    return sum(values, ZERO)


@dataclass(frozen=True)
class CompanyContext:
    id: int
    name: str
    currency: str
    currency_id: int
    last_month: int
    last_day: int
    decimals: dict[int, int]  # decimal places by currency ID

    @property
    def info(self) -> Company:
        return Company(id=self.id, name=self.name, currency=self.currency)

    def fiscal_year_start(self, on: date) -> date:
        return fiscal_year_start(on, self.last_month, self.last_day)

    def money(self, value: Any, currency_id: int | None = None) -> Decimal:
        """Round to the currency's decimals. Odoo sends `false` for the sum of no lines."""
        places = self.decimals[currency_id or self.currency_id]
        return Decimal(value or 0).quantize(Decimal(1).scaleb(-places))

    def scope(self, date_from: date | None, date_to: date, include_draft: bool) -> ReportScope:
        return ReportScope(
            company=self.info,
            date_from=date_from,
            date_to=date_to,
            entries="posted and draft" if include_draft else "posted only",
        )


class OdooQueries:
    def __init__(self, odoo: OdooClient) -> None:
        self._odoo = odoo

    async def company(self, company_id: int | None) -> CompanyContext:
        """The requested company, or the only one. Never guesses between several."""
        companies = await self._odoo.call(
            "res.company",
            "search_read",
            domain=[],
            fields=["name", "currency_id", "fiscalyear_last_month", "fiscalyear_last_day"],
            order="id",
        )
        chosen = [c for c in companies if company_id in (None, c["id"])]
        if len(chosen) != 1:
            choices = ", ".join(f"{c['name']} (company_id {c['id']})" for c in companies)
            problem = "Unknown company_id" if company_id else "Several companies are available"
            raise InvalidRequestError(f"{problem}. Choose one of: {choices}.")
        row = chosen[0]
        currencies = await self._odoo.call(
            "res.currency",
            "search_read",
            domain=[],
            fields=["decimal_places"],
            context={"active_test": False},
        )
        return CompanyContext(
            id=row["id"],
            name=row["name"],
            currency=row["currency_id"][1],
            currency_id=row["currency_id"][0],
            last_month=int(row["fiscalyear_last_month"]),
            last_day=int(row["fiscalyear_last_day"]),
            decimals={c["id"]: int(c["decimal_places"]) for c in currencies},
        )

    async def today(self) -> date:
        """Today in the Odoo user's time zone, which can differ from the server's date."""
        name = (await self._odoo.call("res.users", "context_get")).get("tz") or "UTC"
        try:
            return datetime.now(ZoneInfo(name)).date()
        except ZoneInfoNotFoundError:
            return datetime.now(ZoneInfo("UTC")).date()

    async def get_context(self) -> AccountingContext:
        """What "today" and "this year" mean for each company."""
        today = await self.today()
        rows = await self._odoo.call("res.company", "search_read", domain=[], fields=["name"])
        companies = await asyncio.gather(*(self.company(row["id"]) for row in rows))
        return AccountingContext(
            today=today,
            companies=[
                CompanyPeriod(
                    company=company.info,
                    fiscal_year_from=company.fiscal_year_start(today),
                    fiscal_year_to=fiscal_year_end(today, company.last_month, company.last_day),
                )
                for company in companies
            ],
        )

    async def period(
        self, company: CompanyContext, date_from: date | None, date_to: date | None
    ) -> tuple[date, date]:
        """Defaults to the fiscal year to date."""
        date_to = date_to or await self.today()
        date_from = date_from or company.fiscal_year_start(date_to)
        check_dates(date_from, date_to)
        return date_from, date_to

    async def read(
        self,
        company: CompanyContext,
        model: str,
        domain: Domain,
        fields: Sequence[str],
        *,
        order: str = "id",
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Row]:
        # active_test off: archived accounts and journals still hold balances.
        return cast(
            list[Row],
            await self._odoo.call(
                model,
                "search_read",
                domain=domain,
                fields=list(fields),
                order=order,
                limit=limit,
                offset=offset,
                context=self._context(company),
            ),
        )

    async def group(
        self,
        company: CompanyContext,
        model: str,
        domain: Domain,
        aggregates: Sequence[str],
        groupby: Sequence[str] = (),
    ) -> list[Row]:
        return cast(
            list[Row],
            await self._odoo.call(
                model,
                "formatted_read_group",
                domain=domain,
                groupby=list(groupby),
                aggregates=list(aggregates),
                context=self._context(company),
            ),
        )

    async def one(
        self,
        company: CompanyContext,
        model: str,
        domain: Domain,
        fields: Sequence[str],
        what: str,
    ) -> Row:
        rows = await self.read(company, model, domain, fields, limit=2)
        if not rows:
            raise OdooNotFoundError(f"No {what} exists in {company.name}.")
        if len(rows) > 1:
            raise InvalidRequestError(f"More than one record matches {what}; use its ID.")
        return rows[0]

    async def count(self, company: CompanyContext, model: str, domain: Domain) -> int:
        return int(
            await self._odoo.call(
                model, "search_count", domain=domain, context=self._context(company)
            )
        )

    async def journal_domain(self, company: CompanyContext, journal_id: int | None) -> Domain:
        """Checks the ID first: an unknown journal must not look like an empty result."""
        if journal_id is None:
            return []
        domain = [["id", "=", journal_id], ["company_id", "=", company.id]]
        await self.one(
            company, "account.journal", domain, ["name"], f"journal with ID {journal_id}"
        )
        return [["journal_id", "=", journal_id]]

    @staticmethod
    def _context(company: CompanyContext) -> dict[str, Any]:
        return {"allowed_company_ids": [company.id], "active_test": False}


def check_dates(date_from: date | None, date_to: date | None) -> None:
    if date_from and date_to and date_from > date_to:
        raise InvalidRequestError(f"date_from {date_from} is after date_to {date_to}.")


def date_domain(field: str, date_from: date | None, date_to: date | None) -> Domain:
    check_dates(date_from, date_to)
    domain: Domain = []
    if date_from:
        domain.append([field, ">=", date_from.isoformat()])
    if date_to:
        domain.append([field, "<=", date_to.isoformat()])
    return domain


def record_domain(record_id: int | None, number: str | None, what: str) -> tuple[Domain, str]:
    """Find one record by ID or by its number, never both."""
    if record_id is not None and number is None:
        return [["id", "=", record_id]], f"{what} with ID {record_id}"
    if number is not None and record_id is None:
        return [["name", "=", number]], f"{what} numbered {number}"
    raise InvalidRequestError(f"Give either the ID or the number of the {what}, not both.")


Order = Literal["newest", "oldest", "largest", "smallest"]
