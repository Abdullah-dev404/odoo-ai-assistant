"""Payments recorded in Odoo."""

import asyncio
from collections.abc import Sequence
from datetime import date

from app.schemas.documents import InvoiceKind, Payment, PaymentList
from app.services.base import (
    CompanyContext,
    Domain,
    OdooQueries,
    Row,
    date_domain,
    escape_like,
    name_of,
    text,
)

PAYMENT = "account.payment"
FIELDS = (
    "name",
    "date",
    "partner_id",
    "payment_type",
    "state",
    "journal_id",
    "memo",
    "currency_id",
    "amount",
    "amount_company_currency_signed",
)


class PaymentService(OdooQueries):
    @staticmethod
    def _payment(company: CompanyContext, row: Row) -> Payment:
        currency_id, currency = row["currency_id"]
        return Payment(
            id=row["id"],
            number=text(row["name"]),
            date=row["date"],
            partner=name_of(row["partner_id"]),
            direction="received" if row["payment_type"] == "inbound" else "sent",
            state=row["state"],
            journal=row["journal_id"][1],
            memo=text(row["memo"]),
            currency=currency,
            amount=company.money(row["amount"], currency_id),
            amount_company_currency=abs(company.money(row["amount_company_currency_signed"])),
        )

    async def get_payments(
        self,
        *,
        kind: InvoiceKind,
        company_id: int | None = None,
        partner_name: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        payment_states: Sequence[str] = ("paid", "reconciled"),
        limit: int = 50,
    ) -> PaymentList:
        company = await self.company(company_id)
        domain: Domain = [
            ["company_id", "=", company.id],
            ["partner_type", "=", "customer" if kind == "customer" else "supplier"],
            ["state", "in", list(payment_states)],
            *date_domain("date", date_from, date_to),
        ]
        if partner_name:
            domain.append(["partner_id.complete_name", "ilike", escape_like(partner_name)])
        signed = "amount_company_currency_signed:sum"
        rows, (sums,) = await asyncio.gather(
            self.read(company, PAYMENT, domain, FIELDS, order="date desc, id desc", limit=limit),
            self.group(company, PAYMENT, domain, [signed, "__count"]),
        )
        return PaymentList(
            company=company.info,
            kind=kind,
            date_from=date_from,
            date_to=date_to,
            payments=[self._payment(company, row) for row in rows],
            total_matching=sums["__count"],
            net_total=(1 if kind == "customer" else -1) * company.money(sums[signed]),
            truncated=sums["__count"] > len(rows),
            notes=[
                "Lists registered payments. Money matched to an invoice straight from a bank "
                "statement has no payment record; get_payment_status shows it per invoice."
            ],
        )
