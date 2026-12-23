from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from app.schemas.accounting import Company

InvoiceKind = Literal["customer", "vendor"]
PaymentStatus = Literal[
    "not_paid", "in_payment", "paid", "partial", "reversed", "blocked", "invoicing_legacy"
]
InvoiceState = Literal["draft", "posted", "cancel"]


class Invoice(BaseModel):
    """`amount_*` are in the document currency. Credit notes have negative company amounts."""

    id: int
    number: str
    type: str
    partner_id: int | None
    partner: str | None
    reference: str | None
    invoice_date: date | None
    accounting_date: date
    due_date: date | None
    days_overdue: int
    state: InvoiceState
    payment_status: PaymentStatus
    currency: str
    amount_total: Decimal
    amount_due: Decimal
    total_company_currency: Decimal
    due_company_currency: Decimal


class InvoiceList(BaseModel):
    """Totals cover ALL matching documents, in company currency, even when truncated."""

    company: Company
    kind: InvoiceKind
    as_of: date
    filters: list[str]
    invoices: list[Invoice]
    total_matching: int
    total_amount: Decimal
    total_due: Decimal
    truncated: bool
    notes: list[str]


class InvoiceLine(BaseModel):
    description: str | None
    account: str | None
    quantity: Decimal
    unit_price: Decimal
    subtotal: Decimal
    total: Decimal


class AppliedPayment(BaseModel):
    """A payment, credit note or other entry matched with the invoice."""

    date: date
    reference: str | None
    amount: Decimal
    currency: str


class InvoiceDetails(BaseModel):
    company: Company
    invoice: Invoice
    amount_untaxed: Decimal
    amount_tax: Decimal
    lines: list[InvoiceLine]
    applied: list[AppliedPayment]


class PaymentStatusResult(BaseModel):
    company: Company
    invoice: Invoice
    explanation: str
    applied: list[AppliedPayment]


class Payment(BaseModel):
    id: int
    number: str | None
    date: date
    partner: str | None
    direction: Literal["received", "sent"]
    state: str
    journal: str
    memo: str | None
    currency: str
    amount: Decimal
    amount_company_currency: Decimal


class PaymentList(BaseModel):
    """`net_total`: received minus sent for customers, sent minus received for vendors."""

    company: Company
    kind: InvoiceKind
    date_from: date | None
    date_to: date | None
    payments: list[Payment]
    total_matching: int
    net_total: Decimal
    truncated: bool
    notes: list[str]


class OpenItem(BaseModel):
    line_id: int
    due_date: date | None
    date: date
    entry: str
    account: str
    partner: str | None
    description: str | None
    amount: Decimal
    open_amount: Decimal


class OpenItemList(BaseModel):
    """Company currency. Positive amounts are debit (or money in), negative are credit."""

    company: Company
    source: Literal["ledger", "bank_statement"]
    items: list[OpenItem]
    total_matching: int
    total_open: Decimal
    truncated: bool


class ReconciliationLine(BaseModel):
    line_id: int
    account: str
    partner: str | None
    amount: Decimal
    open_amount: Decimal
    status: Literal["reconciled", "partially reconciled", "not reconciled"]
    matched_with: list[str]


class ReconciliationStatus(BaseModel):
    company: Company
    entry_id: int
    entry: str
    state: str
    lines: list[ReconciliationLine]
