"""Create, post and reverse journal entries. Posting and reversing also cover invoices and bills."""

from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.operations import OperationResult, Proposal, Value
from app.services.base import CompanyContext, Domain, Row, day, name_of, record_domain, total
from app.services.errors import InvalidRequestError
from app.services.operations.common import (
    DRAFT_EFFECT,
    LINE,
    MOVE,
    TYPE_NAMES,
    Operation,
    Prepared,
    facts,
    move_label,
)

PARTNER_ACCOUNTS = ("asset_receivable", "liability_payable")
MAX_LINES_SHOWN = 100


class EntryLine(BaseModel):
    account_code: str = Field(min_length=1, max_length=64)
    debit: Decimal = Field(default=Decimal(0), ge=0, max_digits=15, decimal_places=6)
    credit: Decimal = Field(default=Decimal(0), ge=0, max_digits=15, decimal_places=6)
    description: str | None = Field(default=None, max_length=500)
    partner_name: str | None = Field(
        default=None, max_length=100, description="Expected on receivable and payable accounts."
    )
    partner_id: int | None = Field(default=None, gt=0)


class EntryRequest(BaseModel):
    lines: list[EntryLine] = Field(min_length=2, max_length=50)
    entry_date: date | None = None
    reference: str | None = None
    journal: str | None = None
    company_id: int | None = None


class EntrySelection(BaseModel):
    entry_id: int | None = None
    number: str | None = None
    company_id: int | None = None


class ReverseRequest(EntrySelection):
    reversal_date: date | None = None
    reason: str | None = None


class EntryOperation[R: BaseModel](Operation[R]):
    async def read_back(self, prepared: Prepared, record_id: int) -> OperationResult:
        row = await self.one(
            prepared.company,
            MOVE,
            [["id", "=", record_id]],
            ["name", "state", "date", "move_type"],
            f"entry with ID {record_id}",
        )
        planned = prepared.plan.get("date")
        notes = []
        if planned and planned != row["date"]:
            notes.append(f"Odoo changed the accounting date from {planned} to {row['date']}.")
        return OperationResult(
            record_id=record_id,
            reference=move_label(row),
            status=row["state"],
            facts=facts(
                ("Type", TYPE_NAMES[row["move_type"]]), ("Accounting date", day(row["date"]))
            ),
            notes=notes,
        )

    async def find(self, request: EntrySelection, fields: list[str]) -> tuple[CompanyContext, Row]:
        domain, what = record_domain(request.entry_id, request.number, "journal entry")
        company = await self.company(request.company_id)
        row = await self.one(
            company,
            MOVE,
            [*domain, ["company_id", "=", company.id]],
            [
                "name",
                "state",
                "move_type",
                "date",
                "invoice_date",
                "ref",
                "partner_id",
                "journal_id",
                "amount_total_signed",
                *fields,
            ],
            what,
        )
        return company, row

    async def items(self, company: CompanyContext, move_id: int) -> list[dict[str, Value | None]]:
        rows = await self.read(
            company,
            LINE,
            [["move_id", "=", move_id], ["account_id", "!=", False]],
            ["account_id", "partner_id", "name", "debit", "credit"],
        )
        if not rows:
            raise InvalidRequestError("This entry has no lines.")
        if len(rows) > MAX_LINES_SHOWN:
            raise InvalidRequestError(
                f"This entry has {len(rows)} lines, too many to review here. Do it in Odoo."
            )
        return [
            {
                "account": row["account_id"][1],
                "partner": name_of(row["partner_id"]),
                "description": row["name"] or None,
                "debit": company.money(row["debit"]),
                "credit": company.money(row["credit"]),
            }
            for row in rows
        ]

    @staticmethod
    def totals(
        company: CompanyContext, lines: list[dict[str, Value | None]]
    ) -> list[tuple[str, Value | None]]:
        return [
            (f"Total {side} ({company.currency})", total(Decimal(str(row[side])) for row in lines))
            for side in ("debit", "credit")
        ]


class CreateJournalEntry(EntryOperation[EntryRequest]):
    name = "create_journal_entry"
    request_type = EntryRequest

    async def prepare(self, request: EntryRequest) -> Prepared:
        company = await self.company(request.company_id)
        entry_date = request.entry_date or await self.today()
        shown: list[dict[str, Value | None]] = []
        commands: list[list[Any]] = []
        warnings: list[str] = []
        for line in request.lines:
            if bool(line.debit) == bool(line.credit):
                raise InvalidRequestError("Each line needs either a debit or a credit, not both.")
            debit, credit = (self.exact(company, side) for side in (line.debit, line.credit))
            account = await self.account(company, line.account_code)
            label = f"{account['code']} {account['name']}"
            partner = (
                await self.partner(company, line.partner_name, line.partner_id)
                if line.partner_name or line.partner_id
                else None
            )
            if account["account_type"] in PARTNER_ACCOUNTS and not partner:
                warnings.append(f"{label} has no customer or vendor, so nobody's balance changes.")
            commands.append(
                [
                    0,
                    0,
                    {
                        "account_id": account["id"],
                        "partner_id": partner["id"] if partner else False,
                        "name": line.description or request.reference or False,
                        "debit": float(debit),
                        "credit": float(credit),
                        # Without this, Odoo adds the account's default taxes as extra lines.
                        "tax_ids": [[6, 0, []]],
                    },
                ]
            )
            shown.append(
                {
                    "account": label,
                    "partner": partner["name"] if partner else None,
                    "description": line.description,
                    "debit": debit,
                    "credit": credit,
                }
            )
        sums = self.totals(company, shown)
        if sums[0][1] != sums[1][1]:
            raise InvalidRequestError(
                f"The entry does not balance: debit {sums[0][1]}, credit {sums[1][1]}."
            )
        await self.check_lock_date(company, entry_date)
        if request.journal:
            journal = await self.journal(company, ["general"], request.journal)
        else:
            result = await self.write(
                company,
                MOVE,
                "onchange",
                context={"default_move_type": "entry"},
                values={"move_type": "entry", "date": entry_date.isoformat()},
                field_names=[],
                fields_spec={"journal_id": {"fields": {"display_name": {}}}},
            )
            default = result["value"]["journal_id"]
            if not default:
                raise InvalidRequestError("This company has no journal for journal entries.")
            journal = {"id": default["id"], "name": default["display_name"]}

        values = {
            "move_type": "entry",
            "date": entry_date.isoformat(),
            "journal_id": journal["id"],
            "ref": request.reference or False,
            "line_ids": commands,
        }
        similar = await self.read(
            company,
            MOVE,
            [
                ["company_id", "=", company.id],
                ["move_type", "=", "entry"],
                ["journal_id", "=", journal["id"]],
                ["date", "=", values["date"]],
                ["state", "!=", "cancel"],
                ["amount_total", "=", float(Decimal(str(sums[0][1])))],
            ],
            ["name"],
        )
        if similar:
            labels = ", ".join(move_label(row) for row in similar)
            warnings.append(f"Possible duplicate: {labels} has the same journal, date and amount.")
        warnings += await self.date_warnings(entry_date)
        return Prepared(
            company,
            Proposal(
                title="Create journal entry",
                effect=DRAFT_EFFECT,
                company=company.info,
                facts=facts(
                    ("Date", entry_date),
                    ("Journal", journal["name"]),
                    ("Reference", request.reference),
                    *sums,
                ),
                lines=shown,
                warnings=warnings,
            ),
            {"values": values, "date": values["date"]},
        )

    async def apply(self, prepared: Prepared) -> int:
        values = prepared.plan["values"]
        match: Domain = [
            [name, "=", values[name]] for name in ("move_type", "date", "journal_id", "ref")
        ]
        return await self.create(prepared.company, MOVE, values, match)


class PostJournalEntry(EntryOperation[EntrySelection]):
    name = "post_journal_entry"
    request_type = EntrySelection

    async def prepare(self, request: EntrySelection) -> Prepared:
        company, row = await self.find(
            request, ["duplicated_ref_ids", "amount_total", "currency_id"]
        )
        label, kind = move_label(row), TYPE_NAMES[row["move_type"]]
        if row["state"] != "draft":
            raise InvalidRequestError(f"{label} is {row['state']}, so it cannot be posted.")
        if row["move_type"].startswith("in_") and not row["invoice_date"]:
            raise InvalidRequestError(f"{label} has no bill date. Set it first (update_invoice).")
        lines = await self.items(company, row["id"])
        journal = await self.one(
            company, "account.journal", [["id", "=", row["journal_id"][0]]], ["type"], "journal"
        )
        accounting_date = date.fromisoformat(row["date"])
        await self.check_lock_date(company, accounting_date, journal["type"])
        warnings = await self.date_warnings(accounting_date)
        if row["duplicated_ref_ids"]:
            others = await self.read(
                company, MOVE, [["id", "in", row["duplicated_ref_ids"]]], ["name"]
            )
            labels = ", ".join(move_label(other) for other in others)
            warnings.insert(0, f"Possible duplicate of {labels}.")
        document = row["move_type"] != "entry"
        return Prepared(
            company,
            Proposal(
                title=f"Post {kind.lower()} {label}",
                effect="Posts it to the books. A posted entry can be reversed, but not deleted.",
                company=company.info,
                facts=facts(
                    ("Partner", name_of(row["partner_id"])),
                    ("Accounting date", accounting_date),
                    ("Journal", row["journal_id"][1]),
                    ("Reference", row["ref"] or None),
                    (
                        f"Total ({row['currency_id'][1]})",
                        company.money(row["amount_total"], row["currency_id"][0])
                        if document
                        else None,
                    ),
                    *self.totals(company, lines),
                ),
                lines=lines,
                warnings=warnings,
            ),
            # Invoices without a date get today's when posted.
            {"id": row["id"], "date": row["date"] if row["invoice_date"] or not document else None},
        )

    async def apply(self, prepared: Prepared) -> int:
        move_id, company = prepared.plan["id"], prepared.company

        async def is_done() -> bool:
            domain = [["id", "=", move_id], ["state", "=", "posted"]]
            return bool(await self.count(company, MOVE, domain))

        await self.change(lambda: self.write(company, MOVE, "action_post", [move_id]), is_done)
        return int(move_id)


class ReverseJournalEntry(EntryOperation[ReverseRequest]):
    name = "reverse_journal_entry"
    request_type = ReverseRequest

    async def prepare(self, request: ReverseRequest) -> Prepared:
        company, row = await self.find(
            request,
            ["reversal_move_ids", "reversed_entry_id", "origin_payment_id", "statement_line_id"],
        )
        label, kind = move_label(row), TYPE_NAMES[row["move_type"]]
        if row["state"] != "posted":
            raise InvalidRequestError(
                f"{label} is {row['state']}. Only posted entries are reversed."
            )
        if row["origin_payment_id"] or row["statement_line_id"]:
            raise InvalidRequestError(
                f"{label} belongs to a payment or bank statement. Undo it there, in Odoo."
            )
        if row["reversal_move_ids"]:
            others = await self.read(
                company,
                MOVE,
                [["id", "in", row["reversal_move_ids"]], ["state", "!=", "cancel"]],
                ["name"],
            )
            if others:
                labels = ", ".join(move_label(other) for other in others)
                raise InvalidRequestError(f"{label} already has a reversal: {labels}.")
        today = await self.today()
        reversal_date = request.reversal_date or today
        if reversal_date > today:
            raise InvalidRequestError("The reversal date cannot be in the future.")
        journal = await self.one(
            company, "account.journal", [["id", "=", row["journal_id"][0]]], ["type"], "journal"
        )
        await self.check_lock_date(company, reversal_date, journal["type"])
        lines = await self.items(company, row["id"])
        for line in lines:  # what the reversal will hold
            line["debit"], line["credit"] = line["credit"], line["debit"]
        if row["move_type"] == "entry":
            effect = "Creates and posts the opposite entry, and matches the two with each other."
        else:
            effect = "Creates a draft credit note for the full amount. Post it separately."
        return Prepared(
            company,
            Proposal(
                title=f"Reverse {kind.lower()} {label}",
                effect=effect,
                company=company.info,
                facts=facts(
                    ("Partner", name_of(row["partner_id"])),
                    ("Original date", day(row["date"])),
                    ("Reversal date", reversal_date),
                    ("Journal", row["journal_id"][1]),
                    ("Reason", request.reason),
                    *self.totals(company, lines),
                ),
                lines=lines,
                warnings=await self.date_warnings(reversal_date),
            ),
            {
                "id": row["id"],
                "wizard": {
                    "move_ids": [[6, 0, [row["id"]]]],
                    "company_id": company.id,
                    "journal_id": row["journal_id"][0],
                    "date": reversal_date.isoformat(),
                    "reason": request.reason or False,
                },
            },
        )

    async def apply(self, prepared: Prepared) -> int:
        move_id, company = prepared.plan["id"], prepared.company
        context = {"active_model": MOVE, "active_ids": [move_id]}
        after_id = await self.newest_id(company, MOVE)
        result: list[int] = []

        async def send() -> None:
            wizard = await self.write(
                company,
                "account.move.reversal",
                "create",
                context=context,
                vals_list=[prepared.plan["wizard"]],
            )
            action = await self.write(
                company, "account.move.reversal", "refund_moves", wizard, context
            )
            result.append(int(action["res_id"]))

        async def is_done() -> bool:
            rows = await self.read(
                company, MOVE, [["id", ">", after_id], ["reversed_entry_id", "=", move_id]], []
            )
            result.extend(int(row["id"]) for row in rows)
            return len(rows) == 1

        await self.change(send, is_done)
        return result[0]
