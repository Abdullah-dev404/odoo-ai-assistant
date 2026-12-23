"""Journal entries, account transactions and the general ledger."""

import asyncio
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from app.schemas.accounting import (
    AccountTransactions,
    GeneralLedger,
    JournalEntry,
    JournalEntryList,
    JournalEntrySummary,
    LedgerAccount,
    LedgerLine,
)
from app.services.accounting_service import LINE, AccountingService, ledger_domain
from app.services.base import (
    CompanyContext,
    Domain,
    OdooQueries,
    Row,
    date_domain,
    escape_like,
    name_of,
    record_domain,
    text,
    total,
)
from app.services.odoo_client import OdooClient
from app.services.report_service import ReportService

MOVE = "account.move"
MOVE_FIELDS = (
    "name",
    "date",
    "journal_id",
    "partner_id",
    "ref",
    "move_type",
    "state",
    "amount_total",
    "amount_total_signed",
    "currency_id",
)
LINE_FIELDS = (
    "date",
    "move_id",
    "move_name",
    "parent_state",
    "account_id",
    "partner_id",
    "name",
    "ref",
    "debit",
    "credit",
    "currency_id",
    "amount_currency",
)
TYPE_NAMES = {
    "entry": "Journal Entry",
    "out_invoice": "Customer Invoice",
    "out_refund": "Customer Credit Note",
    "in_invoice": "Vendor Bill",
    "in_refund": "Vendor Credit Note",
    "out_receipt": "Sales Receipt",
    "in_receipt": "Purchase Receipt",
}


def number_of(row: Row) -> str:
    """Drafts have no number until they are posted."""
    name = row["name"]
    return name if name and name != "/" else f"Draft (ID {row['id']})"


class JournalService(OdooQueries):
    def __init__(self, odoo: OdooClient) -> None:
        super().__init__(odoo)
        self._accounting = AccountingService(odoo)
        self._reports = ReportService(odoo)

    @staticmethod
    def _entry(company: CompanyContext, row: Row) -> JournalEntrySummary:
        currency_id, currency = row["currency_id"]
        return JournalEntrySummary(
            id=row["id"],
            number=number_of(row),
            date=row["date"],
            journal=row["journal_id"][1],
            partner=name_of(row["partner_id"]),
            reference=text(row["ref"]),
            type=TYPE_NAMES[row["move_type"]],
            state=row["state"],
            amount=company.money(row["amount_total"], currency_id),
            currency=currency,
            amount_company_currency=abs(company.money(row["amount_total_signed"])),
        )

    @staticmethod
    def _line(company: CompanyContext, row: Row, running: Decimal | None = None) -> LedgerLine:
        currency_id, currency = row["currency_id"]
        foreign = currency_id != company.currency_id
        return LedgerLine(
            id=row["id"],
            date=row["date"],
            entry_id=row["move_id"][0],
            entry=number_of({"name": row["move_name"], "id": row["move_id"][0]}),
            state=row["parent_state"],
            account=row["account_id"][1],
            partner=name_of(row["partner_id"]),
            description=text(row["name"]),
            reference=text(row["ref"]),
            debit=company.money(row["debit"]),
            credit=company.money(row["credit"]),
            running_balance=running,
            foreign_currency=currency if foreign else None,
            foreign_amount=company.money(row["amount_currency"], currency_id) if foreign else None,
        )

    async def get_journal_entries(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        company_id: int | None = None,
        journal_id: int | None = None,
        search: str | None = None,
        entry_states: Sequence[str] = ("posted",),
        limit: int = 50,
    ) -> JournalEntryList:
        company = await self.company(company_id)
        domain: Domain = [
            ["company_id", "=", company.id],
            ["state", "in", list(entry_states)],
            *date_domain("date", date_from, date_to),
            *await self.journal_domain(company, journal_id),
        ]
        if search:
            term = escape_like(search)
            fields = ("name", "ref", "partner_id.name")
            domain += ["|", "|", *([field, "ilike", term] for field in fields)]
        rows, matching = await asyncio.gather(
            self.read(company, MOVE, domain, MOVE_FIELDS, order="date desc, id desc", limit=limit),
            self.count(company, MOVE, domain),
        )
        return JournalEntryList(
            company=company.info,
            entries=[self._entry(company, row) for row in rows],
            total_matching=matching,
            truncated=matching > len(rows),
        )

    async def get_journal_entry(
        self,
        *,
        entry_id: int | None = None,
        number: str | None = None,
        company_id: int | None = None,
    ) -> JournalEntry:
        domain, what = record_domain(entry_id, number, "journal entry")
        company = await self.company(company_id)
        move = await self.one(
            company, MOVE, [*domain, ["company_id", "=", company.id]], MOVE_FIELDS, what
        )
        rows = await self.read(
            company,
            LINE,
            [["move_id", "=", move["id"]], ["account_id", "!=", False]],
            LINE_FIELDS,
        )
        lines = [self._line(company, row) for row in rows]
        debit = company.money(total(line.debit for line in lines))
        credit = company.money(total(line.credit for line in lines))
        return JournalEntry(
            company=company.info,
            entry=self._entry(company, move),
            lines=lines,
            total_debit=debit,
            total_credit=credit,
            is_balanced=debit == credit,
        )

    async def get_account_transactions(
        self,
        *,
        account_id: int | None = None,
        account_code: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        company_id: int | None = None,
        journal_id: int | None = None,
        include_draft: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> AccountTransactions:
        company = await self.company(company_id)
        account = await self._accounting.account(company, account_id, account_code)
        start, end = await self.period(company, date_from, date_to)
        journal = await self.journal_domain(company, journal_id)
        base = [
            *ledger_domain(company, include_draft),
            ["account_id", "=", account.id],
            *date_domain("date", start, end),
        ]
        summary, rows = await asyncio.gather(
            self._accounting.balance(company, account, start, end, include_draft),
            self.read(
                company,
                LINE,
                [*base, *journal],
                LINE_FIELDS,
                order="date, id",
                limit=limit + 1,
                offset=offset,
            ),
        )
        lines = []
        if journal:
            # Lines of other journals are hidden, so a running balance would be wrong.
            lines = [self._line(company, row) for row in rows[:limit]]
        elif rows:
            running = summary.opening_balance + await self._sum_before(company, base, rows[0])
            for row in rows[:limit]:
                running += company.money(row["debit"]) - company.money(row["credit"])
                lines.append(self._line(company, row, running))
        return AccountTransactions(
            summary=summary, lines=lines, offset=offset, truncated=len(rows) > limit
        )

    async def _sum_before(self, company: CompanyContext, base: Domain, first: Row) -> Decimal:
        """Total of the lines on earlier pages."""
        same_day = ["&", ["date", "=", first["date"]], ["id", "<", first["id"]]]
        domain = [*base, "|", ["date", "<", first["date"]], *same_day]
        (row,) = await self.group(company, LINE, domain, ["balance:sum"])
        return company.money(row["balance:sum"])

    async def get_general_ledger(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        company_id: int | None = None,
        include_draft: bool = False,
        line_limit: int = 200,
    ) -> GeneralLedger:
        company = await self.company(company_id)
        start, end = await self.period(company, date_from, date_to)
        trial, rows = await asyncio.gather(
            self._reports.trial_balance(company, start, end, include_draft),
            self.read(
                company,
                LINE,
                [*ledger_domain(company, include_draft), *date_domain("date", start, end)],
                LINE_FIELDS,
                order="account_id, date, id",
                limit=line_limit + 1,
            ),
        )
        by_account: dict[int, list[Row]] = {}
        for row in rows[:line_limit]:
            by_account.setdefault(row["account_id"][0], []).append(row)
        accounts = []
        for summary in trial.rows:
            running = summary.opening_balance
            lines = []
            for row in by_account.get(summary.account.id, []):
                running += company.money(row["debit"]) - company.money(row["credit"])
                lines.append(self._line(company, row, running))
            accounts.append(LedgerAccount(summary=summary, lines=lines))
        truncated = len(rows) > line_limit
        notes = list(trial.notes)
        if truncated:
            notes.append(
                "Too many lines to list them all. The totals of each account are still complete; "
                "use get_account_transactions to page through one account."
            )
        return GeneralLedger(
            scope=trial.scope, accounts=accounts, lines_truncated=truncated, notes=notes
        )
