"""Create, change and cancel customer invoices and vendor bills. All of them as drafts."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.operations import OperationResult, Proposal, Value
from app.services.base import CompanyContext, Domain, Row, day, name_of, record_domain
from app.services.errors import InvalidRequestError
from app.services.operations.common import (
    DRAFT_EFFECT,
    LINE,
    MOVE,
    TYPE_NAMES,
    Operation,
    Prepared,
    command_ids,
    command_names,
    facts,
    move_label,
)

DOCUMENT_TYPES = ["out_invoice", "in_invoice", "out_refund", "in_refund"]
JOURNAL_TYPES: dict[str, Literal["sale", "purchase"]] = {
    "out_invoice": "sale",
    "out_refund": "sale",
    "in_invoice": "purchase",
    "in_refund": "purchase",
}
NAMED: dict[str, Any] = {"fields": {"display_name": {}}}


class DocumentLine(BaseModel):
    description: str = Field(min_length=1, max_length=500)
    quantity: Decimal = Field(default=Decimal(1), gt=0, max_digits=15, decimal_places=6)
    unit_price: Decimal = Field(
        max_digits=15, decimal_places=6, description="Price of one unit, as the user gave it."
    )
    account_code: str | None = Field(
        default=None, max_length=64, description="Omit it to use Odoo's default account."
    )
    taxes: list[str] | None = Field(
        default=None,
        max_length=10,
        description="Tax names from get_taxes. Omit for Odoo's default taxes; [] for no tax.",
    )


class DocumentRequest(BaseModel):
    lines: list[DocumentLine] = Field(min_length=1, max_length=50)
    partner_name: str | None = None
    partner_id: int | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    reference: str | None = None
    currency: str | None = None
    journal: str | None = None
    company_id: int | None = None


@dataclass(frozen=True)
class Preview:
    """Odoo's own calculation of an unsaved document."""

    currency: str
    currency_id: int
    journal: str
    journal_id: int
    accounting_date: date
    due_date: date | None
    untaxed: Decimal
    tax: Decimal
    total: Decimal
    company_total: Decimal
    duplicate_ids: list[int]
    shown: list[dict[str, Value | None]]
    commands: list[list[Any]]


class DocumentOperation[R: BaseModel](Operation[R]):
    async def tax_ids(
        self, company: CompanyContext, names: list[str], use: Literal["sale", "purchase"]
    ) -> list[int]:
        rows = await self.read(
            company,
            "account.tax",
            [["type_tax_use", "=", use], ["active", "=", True]],
            ["name"],
        )
        ids = []
        for name in names:
            matches = [r["id"] for r in rows if r["name"].casefold() == name.strip().casefold()]
            if len(matches) != 1:
                known = ", ".join(sorted({row["name"] for row in rows})) or "none"
                raise InvalidRequestError(
                    f'No single {use} tax is called "{name}". Available: {known}.'
                )
            ids += matches
        return ids

    async def preview(
        self,
        company: CompanyContext,
        move_type: str,
        head: dict[str, Any],
        lines: list[DocumentLine],
    ) -> Preview:
        """Let Odoo compute accounts, taxes, due date and totals, exactly as its own form does."""
        context = {"default_move_type": move_type}
        use = JOURNAL_TYPES[move_type]
        head = {"move_type": move_type, **head}
        commands: list[list[Any]] = []
        for line in lines:
            values: dict[str, Any] = {
                "name": line.description,
                "quantity": float(line.quantity),
                "price_unit": float(line.unit_price),
            }
            if line.account_code:
                values["account_id"] = (await self.account(company, line.account_code))["id"]
            if line.taxes is not None:
                ids = await self.tax_ids(company, line.taxes, use)
                values["tax_ids"] = [[6, 0, ids]]
            result = await self.write(
                company,
                LINE,
                "onchange",
                context=context,
                values={**values, "display_type": "product", "move_id": head},
                field_names=[],
                fields_spec={"account_id": NAMED, "tax_ids": NAMED},
            )
            computed = result["value"]
            values.setdefault("account_id", (computed.get("account_id") or {}).get("id"))
            values.setdefault("tax_ids", [[6, 0, command_ids(computed.get("tax_ids"))]])
            if not values["account_id"]:
                raise InvalidRequestError(
                    f'Odoo has no default account for "{line.description}"; give its account_code.'
                )
            commands.append([0, 0, values])

        virtual = [[0, f"line_{n}", command[2]] for n, command in enumerate(commands)]
        result = await self.write(
            company,
            MOVE,
            "onchange",
            context=context,
            values={**head, "invoice_line_ids": virtual},
            field_names=[],
            fields_spec={
                "currency_id": NAMED,
                "journal_id": NAMED,
                "date": {},
                "invoice_date_due": {},
                "tax_totals": {},
                "duplicated_ref_ids": NAMED,
                "invoice_line_ids": {
                    "fields": {
                        "account_id": NAMED,
                        "tax_ids": NAMED,
                        "price_subtotal": {},
                    }
                },
            },
        )
        value = result["value"]
        currency_id = value["currency_id"]["id"]
        totals = value["tax_totals"]

        shown: list[dict[str, Value | None]] = []
        computed_lines = {c[1]: c[2] for c in value["invoice_line_ids"] if c[0] == 0}
        for (_, key, _), line in zip(virtual, lines, strict=True):
            row = computed_lines[key]
            shown.append(
                {
                    "description": line.description,
                    "account": (row.get("account_id") or {}).get("display_name"),
                    "quantity": line.quantity,
                    "unit_price": line.unit_price,
                    "taxes": ", ".join(command_names(row.get("tax_ids"))) or "none",
                    "subtotal": company.money(row["price_subtotal"], currency_id),
                }
            )
        return Preview(
            currency=value["currency_id"]["display_name"],
            currency_id=currency_id,
            journal=value["journal_id"]["display_name"],
            journal_id=value["journal_id"]["id"],
            accounting_date=date.fromisoformat(value["date"]),
            due_date=day(value["invoice_date_due"]),
            untaxed=company.money(totals["base_amount_currency"], currency_id),
            tax=company.money(totals["tax_amount_currency"], currency_id),
            total=company.money(totals["total_amount_currency"], currency_id),
            company_total=company.money(totals["total_amount"]),
            duplicate_ids=command_ids(value.get("duplicated_ref_ids")),
            shown=shown,
            commands=commands,
        )

    async def duplicate_warnings(
        self, company: CompanyContext, ids: list[int], reference: str | None
    ) -> list[str]:
        """Refuse a vendor reference that is already in the books; warn about lookalikes."""
        if not ids:
            return []
        rows = await self.read(company, MOVE, [["id", "in", ids]], ["name", "ref", "move_type"])
        labels = ", ".join(move_label(row) for row in rows)
        same = [
            row
            for row in rows
            if row["move_type"].startswith("in_")
            and reference
            and (row["ref"] or "").strip().casefold() == reference.strip().casefold()
        ]
        if same:
            raise InvalidRequestError(
                f"A bill from this vendor with reference {reference} already exists: "
                f"{', '.join(move_label(row) for row in same)}."
            )
        return [f"Possible duplicate: Odoo already has {labels} with the same date and amount."]

    async def read_back(self, prepared: Prepared, record_id: int) -> OperationResult:
        company = prepared.company
        row = await self.one(
            company,
            MOVE,
            [["id", "=", record_id]],
            ["name", "state", "partner_id", "amount_total", "currency_id", "invoice_date_due"],
            f"document with ID {record_id}",
        )
        total = company.money(row["amount_total"], row["currency_id"][0])
        expected = prepared.plan.get("total")
        notes = []
        if expected is not None and Decimal(expected) != total:
            notes.append(
                f"Odoo's total {total} differs from the confirmed {expected}. "
                "Check the draft before posting it."
            )
        return OperationResult(
            record_id=record_id,
            reference=move_label(row),
            status=row["state"],
            facts=facts(
                ("Partner", name_of(row["partner_id"])),
                ("Total", total),
                ("Currency", row["currency_id"][1]),
                ("Due date", day(row["invoice_date_due"])),
            ),
            notes=notes,
        )


class CreateDocument(DocumentOperation[DocumentRequest]):
    request_type = DocumentRequest
    move_type: str

    async def prepare(self, request: DocumentRequest) -> Prepared:
        company = await self.company(request.company_id)
        partner = await self.partner(company, request.partner_name, request.partner_id)
        invoice_date = request.invoice_date or await self.today()
        use = JOURNAL_TYPES[self.move_type]
        head: dict[str, Any] = {
            "partner_id": partner["id"],
            "invoice_date": invoice_date.isoformat(),
            "ref": request.reference or False,
        }
        if request.due_date:
            if request.due_date < invoice_date:
                raise InvalidRequestError("The due date is before the invoice date.")
            head |= {
                "invoice_date_due": request.due_date.isoformat(),
                "invoice_payment_term_id": False,
            }
        if request.currency:
            code = request.currency.strip().upper()
            head["currency_id"] = (
                await self.one(
                    company,
                    "res.currency",
                    [["name", "=", code], ["active", "=", True]],
                    ["name"],
                    f"active currency {code}",
                )
            )["id"]
        if request.journal:
            head["journal_id"] = (await self.journal(company, [use], request.journal))["id"]

        preview = await self.preview(company, self.move_type, head, request.lines)
        await self.check_lock_date(company, preview.accounting_date, use)
        if preview.total < 0:
            raise InvalidRequestError("The total is negative. Use a credit note instead.")
        warnings = await self.duplicate_warnings(company, preview.duplicate_ids, request.reference)
        warnings += await self.date_warnings(invoice_date)
        if use == "purchase" and not request.reference:
            warnings.append("There is no vendor reference, so duplicates are harder to notice.")

        kind = TYPE_NAMES[self.move_type]
        foreign = preview.currency_id != company.currency_id
        proposal = Proposal(
            title=f"Create {kind.lower()}",
            effect=DRAFT_EFFECT,
            company=company.info,
            facts=facts(
                ("Vendor" if use == "purchase" else "Customer", partner["name"]),
                ("Date", invoice_date),
                ("Due date", preview.due_date),
                ("Reference", request.reference),
                ("Journal", preview.journal),
                ("Currency", preview.currency),
                ("Before tax", preview.untaxed),
                ("Tax", preview.tax),
                ("Total", preview.total),
                (f"Total in {company.currency}", preview.company_total if foreign else None),
            ),
            lines=preview.shown,
            warnings=warnings,
        )
        values = {
            **head,
            "move_type": self.move_type,
            "currency_id": preview.currency_id,
            "journal_id": preview.journal_id,
            "invoice_line_ids": preview.commands,
        }
        return Prepared(company, proposal, {"values": values, "total": str(preview.total)})

    async def apply(self, prepared: Prepared) -> int:
        values = prepared.plan["values"]
        match: Domain = [
            [name, "=", values[name]] for name in ("move_type", "partner_id", "invoice_date")
        ]
        return await self.create(prepared.company, MOVE, values, match)


class CreateCustomerInvoice(CreateDocument):
    name = "create_customer_invoice"
    move_type = "out_invoice"


class CreateVendorBill(CreateDocument):
    name = "create_vendor_bill"
    move_type = "in_invoice"


class DocumentSelection(BaseModel):
    invoice_id: int | None = None
    number: str | None = None
    company_id: int | None = None


class UpdateRequest(DocumentSelection):
    invoice_date: date | None = None
    due_date: date | None = None
    reference: str | None = None
    lines: list[DocumentLine] | None = Field(default=None, min_length=1, max_length=50)


HEAD_FIELDS = [
    "name",
    "state",
    "move_type",
    "partner_id",
    "invoice_date",
    "invoice_date_due",
    "ref",
    "currency_id",
    "journal_id",
    "amount_total",
    "date",
    "write_date",
]


class ExistingDocument[R: DocumentSelection](DocumentOperation[R]):
    async def find(self, request: DocumentSelection) -> tuple[CompanyContext, Row]:
        domain, what = record_domain(request.invoice_id, request.number, "invoice or bill")
        company = await self.company(request.company_id)
        row = await self.one(
            company,
            MOVE,
            [*domain, ["company_id", "=", company.id], ["move_type", "in", DOCUMENT_TYPES]],
            HEAD_FIELDS,
            what,
        )
        return company, row


class UpdateInvoice(ExistingDocument[UpdateRequest]):
    name = "update_invoice"
    request_type = UpdateRequest

    async def prepare(self, request: UpdateRequest) -> Prepared:
        company, row = await self.find(request)
        label = move_label(row)
        if row["state"] != "draft":
            raise InvalidRequestError(
                f"{label} is {row['state']}. Only drafts can be changed; "
                "a posted document is corrected with a credit note (reverse_journal_entry)."
            )
        currency_id = row["currency_id"][0]
        invoice_date = request.invoice_date or day(row["invoice_date"])
        old_total = company.money(row["amount_total"], currency_id)
        changes: list[tuple[str, Value | None]] = []
        values: dict[str, Any] = {}
        for name, title, new in (
            ("invoice_date", "Date", request.invoice_date),
            ("invoice_date_due", "Due date", request.due_date),
            ("ref", "Reference", request.reference),
        ):
            sent = new.isoformat() if isinstance(new, date) else new
            if sent is not None and sent != (row[name] or None):
                values[name] = sent
                changes.append((title, f"{row[name] or 'empty'} → {sent}"))
        if "invoice_date_due" in values:
            if invoice_date and request.due_date and request.due_date < invoice_date:
                raise InvalidRequestError("The due date is before the invoice date.")
            values["invoice_payment_term_id"] = False

        plan: dict[str, Any] = {"id": row["id"], "write_date": row["write_date"]}
        shown: list[dict[str, Value | None]] = []
        duplicate_ids: list[int] = []
        if request.lines:
            head = {
                "partner_id": row["partner_id"][0] if row["partner_id"] else False,
                "currency_id": currency_id,
                "journal_id": row["journal_id"][0],
                "invoice_date": row["invoice_date"],
                "ref": row["ref"],
                **values,
            }
            preview = await self.preview(company, row["move_type"], head, request.lines)
            old_lines = await self.read(
                company,
                LINE,
                [
                    ["move_id", "=", row["id"]],
                    [
                        "display_type",
                        "in",
                        ["product", "line_section", "line_subsection", "line_note"],
                    ],
                ],
                [],
            )
            values["invoice_line_ids"] = [
                *([2, line["id"], 0] for line in old_lines),
                *preview.commands,
            ]
            changes += [
                ("Lines", f"all {len(old_lines)} replaced by the lines below"),
                ("Tax", preview.tax),
                ("Total", f"{old_total} → {preview.total} {preview.currency}"),
            ]
            plan["total"] = str(preview.total)
            shown = preview.shown
            duplicate_ids = [i for i in preview.duplicate_ids if i != row["id"]]
        if not values:
            raise InvalidRequestError("Nothing would change. Say what to change.")
        if request.invoice_date:
            await self.check_lock_date(
                company, request.invoice_date, JOURNAL_TYPES[row["move_type"]]
            )
        warnings = await self.duplicate_warnings(company, duplicate_ids, request.reference)
        if request.invoice_date:
            warnings += await self.date_warnings(request.invoice_date)
        kind = TYPE_NAMES[row["move_type"]]
        return Prepared(
            company,
            Proposal(
                title=f"Change {kind.lower()} {label}",
                effect="Changes the draft in Odoo. It stays a draft.",
                company=company.info,
                facts=facts(("Partner", name_of(row["partner_id"])), *changes),
                lines=shown,
                warnings=warnings,
            ),
            {**plan, "values": values},
        )

    async def apply(self, prepared: Prepared) -> int:
        plan, company = prepared.plan, prepared.company

        async def is_done() -> bool:
            rows = await self.read(company, MOVE, [["id", "=", plan["id"]]], ["write_date"])
            return bool(rows) and rows[0]["write_date"] != plan["write_date"]

        await self.change(
            lambda: self.write(company, MOVE, "write", [plan["id"]], vals=plan["values"]), is_done
        )
        return int(plan["id"])


class CancelInvoice(ExistingDocument[DocumentSelection]):
    name = "cancel_invoice"
    request_type = DocumentSelection

    async def prepare(self, request: DocumentSelection) -> Prepared:
        company, row = await self.find(request)
        label, kind = move_label(row), TYPE_NAMES[row["move_type"]]
        if row["state"] == "cancel":
            raise InvalidRequestError(f"{label} is already cancelled.")
        if row["state"] != "draft":
            raise InvalidRequestError(
                f"{label} is posted, so it is not cancelled but corrected with a credit note: "
                "use reverse_journal_entry."
            )
        currency_id = row["currency_id"][0]
        return Prepared(
            company,
            Proposal(
                title=f"Cancel {kind.lower()} {label}",
                effect="Marks the draft as cancelled. It stays visible in Odoo.",
                company=company.info,
                facts=facts(
                    ("Partner", name_of(row["partner_id"])),
                    ("Date", day(row["invoice_date"])),
                    ("Reference", row["ref"] or None),
                    ("Total", company.money(row["amount_total"], currency_id)),
                    ("Currency", row["currency_id"][1]),
                ),
            ),
            {"id": row["id"]},
        )

    async def apply(self, prepared: Prepared) -> int:
        move_id, company = prepared.plan["id"], prepared.company

        async def is_done() -> bool:
            domain = [["id", "=", move_id], ["state", "=", "cancel"]]
            return bool(await self.count(company, MOVE, domain))

        await self.change(lambda: self.write(company, MOVE, "button_cancel", [move_id]), is_done)
        return int(move_id)
