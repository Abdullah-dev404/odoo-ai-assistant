"""Customer invoices and vendor bills."""

import asyncio
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from app.schemas.documents import (
    AppliedPayment,
    Invoice,
    InvoiceDetails,
    InvoiceKind,
    InvoiceLine,
    InvoiceList,
    PaymentStatusResult,
)
from app.services.base import (
    CompanyContext,
    Domain,
    OdooQueries,
    Order,
    Row,
    date_domain,
    day,
    escape_like,
    id_of,
    name_of,
    record_domain,
    text,
)
from app.services.errors import InvalidRequestError
from app.services.journal_service import MOVE, TYPE_NAMES, number_of

# "in_payment" is left out: Odoo has the payment and only awaits the bank statement.
UNPAID = ("not_paid", "partial", "blocked")
DOCUMENTS = {
    "customer": ("out_invoice", "out_receipt"),
    "vendor": ("in_invoice", "in_receipt"),
}
CREDIT_NOTES = {"customer": "out_refund", "vendor": "in_refund"}
ALL_TYPES = [t for t in TYPE_NAMES if t != "entry"]
SIGNED = ("amount_total_signed:sum", "amount_residual_signed:sum")

INVOICE_FIELDS = (
    "name",
    "move_type",
    "partner_id",
    "ref",
    "invoice_date",
    "date",
    "invoice_date_due",
    "state",
    "payment_state",
    "currency_id",
    "amount_untaxed",
    "amount_tax",
    "amount_total",
    "amount_residual",
    "amount_total_signed",
    "amount_residual_signed",
)

EXPLANATIONS = {
    "not_paid": "Nothing has been paid yet.",
    "partial": "Partly paid; an amount is still due.",
    "in_payment": "A payment is registered but not yet matched with a bank statement.",
    "paid": "Fully paid.",
    "reversed": "Cancelled out by a credit note or reversal.",
    "blocked": "Payment is blocked in Odoo; the amount is still due.",
    "invoicing_legacy": "Paid outside Odoo's current payment tracking.",
}


class InvoiceService(OdooQueries):
    @staticmethod
    def _invoice(company: CompanyContext, row: Row, today: date) -> Invoice:
        # Odoo signs company amounts from the ledger's side; show bills as positive amounts owed.
        sign = 1 if row["move_type"].startswith("out_") else -1
        currency_id, currency = row["currency_id"]
        due = day(row["invoice_date_due"])
        owed = not row["move_type"].endswith("_refund")  # a credit note is never overdue
        outstanding = owed and row["state"] == "posted" and row["payment_state"] in UNPAID
        return Invoice(
            id=row["id"],
            number=number_of(row),
            type=TYPE_NAMES[row["move_type"]],
            partner_id=id_of(row["partner_id"]),
            partner=name_of(row["partner_id"]),
            reference=text(row["ref"]),
            invoice_date=day(row["invoice_date"]),
            accounting_date=row["date"],
            due_date=due,
            days_overdue=max((today - due).days, 0) if due and outstanding else 0,
            state=row["state"],
            payment_status=row["payment_state"],
            currency=currency,
            amount_total=company.money(row["amount_total"], currency_id),
            amount_due=company.money(row["amount_residual"], currency_id),
            total_company_currency=sign * company.money(row["amount_total_signed"]),
            due_company_currency=sign * company.money(row["amount_residual_signed"]),
        )

    async def get_invoices(
        self,
        *,
        kind: InvoiceKind,
        company_id: int | None = None,
        partner_id: int | None = None,
        partner_name: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        payment_statuses: Sequence[str] | None = None,
        overdue_only: bool = False,
        min_total: Decimal | None = None,
        max_total: Decimal | None = None,
        invoice_states: Sequence[str] = ("posted",),
        include_credit_notes: bool = False,
        order: Order = "newest",
        limit: int = 50,
    ) -> InvoiceList:
        company = await self.company(company_id)
        today = await self.today()
        types = [*DOCUMENTS[kind], *([CREDIT_NOTES[kind]] if include_credit_notes else [])]
        domain: Domain = [
            ["company_id", "=", company.id],
            ["move_type", "in", types],
            ["state", "in", list(invoice_states)],
            *date_domain("invoice_date", date_from, date_to),
        ]
        filters = [f"state: {', '.join(invoice_states)}"]
        if date_from or date_to:
            filters.append(f"invoice date: {date_from or 'any'} to {date_to or 'any'}")
        if partner_id is not None:
            domain.append(["partner_id", "child_of", [partner_id]])
            filters.append(f"partner ID: {partner_id}")
        if partner_name:
            domain.append(["partner_id.complete_name", "ilike", escape_like(partner_name)])
            filters.append(f"partner name contains: {partner_name}")
        if overdue_only:
            payment_statuses = UNPAID
            domain.append(["invoice_date_due", "<", today.isoformat()])
            filters.append(f"due before {today}")
        if payment_statuses:
            domain.append(["payment_state", "in", list(payment_statuses)])
            filters.append(f"payment status: {', '.join(payment_statuses)}")
        if min_total is not None and max_total is not None and min_total > max_total:
            raise InvalidRequestError("min_total is larger than max_total.")
        # Vendor amounts are negative in Odoo, so the comparison is mirrored.
        sign = 1 if kind == "customer" else -1
        for bound, name, at_least in ((min_total, "at least", True), (max_total, "at most", False)):
            if bound is not None:
                operator = ">=" if at_least == (sign == 1) else "<="
                domain.append(["amount_total_signed", operator, float(sign * bound)])
                filters.append(f"total {name} {bound} {company.currency}")

        ascending = "asc" if sign == 1 else "desc"
        descending = "desc" if sign == 1 else "asc"
        orders = {
            "newest": "invoice_date desc, id desc",
            "oldest": "invoice_date asc, id asc",
            "largest": f"amount_total_signed {descending}, id desc",
            "smallest": f"amount_total_signed {ascending}, id desc",
        }
        rows, (sums,) = await asyncio.gather(
            self.read(company, MOVE, domain, INVOICE_FIELDS, order=orders[order], limit=limit),
            self.group(company, MOVE, domain, [*SIGNED, "__count"]),
        )
        notes = ["Invoices paid by instalments count as overdue only after the last due date."]
        return InvoiceList(
            company=company.info,
            kind=kind,
            as_of=today,
            filters=filters,
            invoices=[self._invoice(company, row, today) for row in rows],
            total_matching=sums["__count"],
            total_amount=sign * company.money(sums[SIGNED[0]]),
            total_due=sign * company.money(sums[SIGNED[1]]),
            truncated=sums["__count"] > len(rows),
            notes=notes if overdue_only else [],
        )

    async def _find(
        self, invoice_id: int | None, number: str | None, company_id: int | None
    ) -> tuple[CompanyContext, Row, Invoice, list[AppliedPayment]]:
        domain, what = record_domain(invoice_id, number, "invoice or bill")
        company = await self.company(company_id)
        row = await self.one(
            company,
            MOVE,
            [*domain, ["company_id", "=", company.id], ["move_type", "in", ALL_TYPES]],
            [*INVOICE_FIELDS, "invoice_payments_widget"],
            what,
        )
        currencies = await self.read(company, "res.currency", [], ["name"])
        names = {c["id"]: c["name"] for c in currencies}
        applied = [
            AppliedPayment(
                date=item["date"],
                reference=text(item.get("ref")) or text(item.get("name")),
                amount=company.money(item["amount"], item["currency_id"]),
                currency=names[item["currency_id"]],
            )
            for item in (row["invoice_payments_widget"] or {}).get("content", [])
        ]
        return company, row, self._invoice(company, row, await self.today()), applied

    async def get_invoice_details(
        self,
        *,
        invoice_id: int | None = None,
        number: str | None = None,
        company_id: int | None = None,
    ) -> InvoiceDetails:
        company, row, invoice, applied = await self._find(invoice_id, number, company_id)
        currency_id = row["currency_id"][0]
        lines = await self.read(
            company,
            "account.move.line",
            [["move_id", "=", row["id"]], ["display_type", "=", "product"]],
            ["name", "account_id", "quantity", "price_unit", "price_subtotal", "price_total"],
        )
        return InvoiceDetails(
            company=company.info,
            invoice=invoice,
            amount_untaxed=company.money(row["amount_untaxed"], currency_id),
            amount_tax=company.money(row["amount_tax"], currency_id),
            lines=[
                InvoiceLine(
                    description=text(line["name"]),
                    account=name_of(line["account_id"]),
                    quantity=Decimal(line["quantity"]),
                    unit_price=Decimal(line["price_unit"]),
                    subtotal=company.money(line["price_subtotal"], currency_id),
                    total=company.money(line["price_total"], currency_id),
                )
                for line in lines
            ],
            applied=applied,
        )

    async def get_payment_status(
        self,
        *,
        invoice_id: int | None = None,
        number: str | None = None,
        company_id: int | None = None,
    ) -> PaymentStatusResult:
        company, _, invoice, applied = await self._find(invoice_id, number, company_id)
        explanation = EXPLANATIONS[invoice.payment_status]
        if invoice.state != "posted":
            explanation = f"This document is {invoice.state}, so no payment is due on it."
        return PaymentStatusResult(
            company=company.info, invoice=invoice, explanation=explanation, applied=applied
        )
