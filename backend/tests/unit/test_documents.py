from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from app.services.errors import InvalidRequestError, OdooNotFoundError
from app.services.invoice_service import InvoiceService
from app.services.payment_service import PaymentService
from app.services.reconciliation_service import ReconciliationService
from tests.unit.fake_odoo import PAYABLE, RECEIVABLE, fake_odoo, line


def move(id_: int, kind: str, amount: str, **extra: Any) -> dict[str, Any]:
    value = Decimal(amount)
    signed = value if kind in ("out_invoice", "in_refund") else -value
    row = {
        "id": id_,
        "name": f"DOC/{id_}",
        "company_id": [1, "Main Co"],
        "move_type": kind,
        "partner_id": [5, "ACME"],
        "ref": False,
        "invoice_date": f"2026-01-{id_:02}",
        "date": f"2026-01-{id_:02}",
        "invoice_date_due": "2026-02-01",
        "state": "posted",
        "payment_state": "not_paid",
        "currency_id": [1, "PKR"],
        "amount_untaxed": value,
        "amount_tax": Decimal(0),
        "amount_total": value,
        "amount_residual": value,
        "amount_total_signed": signed,
        "amount_residual_signed": signed,
        "invoice_payments_widget": False,
    }
    return row | extra


BILLS = [
    move(1, "in_invoice", "100"),
    move(2, "in_invoice", "60000"),
    move(3, "in_invoice", "75000", invoice_date_due="2099-01-01"),
    move(4, "in_invoice", "90000", payment_state="paid", amount_residual_signed=Decimal(0)),
    move(5, "in_invoice", "80000", state="draft"),
    move(6, "in_refund", "50"),
    move(7, "out_invoice", "70000"),
]


async def test_unpaid_bills_above_an_amount() -> None:
    async with fake_odoo([], account_move=BILLS) as odoo:
        result = await InvoiceService(odoo).get_invoices(
            kind="vendor",
            payment_statuses=("not_paid", "partial"),
            min_total=Decimal(50000),
            order="oldest",
        )
    assert [i.id for i in result.invoices] == [2, 3]
    assert result.total_due == Decimal("135000.00")
    assert "total at least 50000 PKR" in result.filters


async def test_vendor_ordering_and_upper_bound_despite_negative_storage() -> None:
    async with fake_odoo([], account_move=BILLS) as odoo:
        service = InvoiceService(odoo)
        largest = await service.get_invoices(kind="vendor", order="largest", limit=1)
        small = await service.get_invoices(kind="vendor", max_total=Decimal(100))
    assert largest.invoices[0].total_company_currency == Decimal("90000.00")
    assert largest.truncated and largest.total_matching == 4
    assert largest.total_amount == Decimal("225100.00")  # all matches, not only the one shown
    assert [i.id for i in small.invoices] == [1]


async def test_overdue_excludes_future_paid_and_credit_notes() -> None:
    async with fake_odoo([], account_move=BILLS) as odoo:
        service = InvoiceService(odoo)
        overdue = await service.get_invoices(kind="vendor", overdue_only=True)
        everything = await service.get_invoices(kind="vendor", include_credit_notes=True)
    assert {i.id for i in overdue.invoices} == {1, 2}
    assert all(i.days_overdue > 0 for i in overdue.invoices)
    refund = next(i for i in everything.invoices if i.id == 6)
    assert refund.days_overdue == 0
    assert refund.total_company_currency == Decimal("-50.00")


async def test_payment_status_lists_what_was_applied() -> None:
    applied = {"date": "2026-01-20", "ref": "PAY/1", "amount": 40.5, "currency_id": 1}
    bill = move(
        8,
        "in_invoice",
        "100",
        payment_state="partial",
        amount_residual=Decimal("59.50"),
        invoice_payments_widget={"content": [applied]},
    )
    async with fake_odoo([], account_move=[bill]) as odoo:
        service = InvoiceService(odoo)
        result = await service.get_payment_status(number="DOC/8")
        with pytest.raises(OdooNotFoundError, match="DOC/9"):
            await service.get_payment_status(number="DOC/9")
        with pytest.raises(InvalidRequestError, match="not both"):
            await service.get_payment_status(number="DOC/8", invoice_id=8)
    assert result.invoice.amount_due == Decimal("59.50")
    assert [(a.reference, a.amount) for a in result.applied] == [("PAY/1", Decimal("40.50"))]


async def test_payments_net_refunds_and_skip_cancelled() -> None:
    def payment(id_: int, direction: str, amount: str, state: str = "paid") -> dict[str, Any]:
        value = Decimal(amount)
        return {
            "id": id_,
            "name": f"PAY/{id_}",
            "company_id": [1, "Main Co"],
            "partner_type": "supplier",
            "payment_type": direction,
            "date": "2026-12-01",
            "partner_id": [5, "ACME"],
            "state": state,
            "journal_id": [2, "Bank"],
            "memo": False,
            "currency_id": [1, "PKR"],
            "amount": value,
            "amount_company_currency_signed": value if direction == "inbound" else -value,
        }

    rows = [
        payment(1, "outbound", "100"),
        payment(2, "inbound", "30", "reconciled"),
        payment(3, "outbound", "999", "canceled"),
    ]
    async with fake_odoo([], account_payment=rows) as odoo:
        result = await PaymentService(odoo).get_payments(kind="vendor")
    assert {(p.id, p.direction) for p in result.payments} == {(1, "sent"), (2, "received")}
    assert result.net_total == Decimal("70.00")


async def test_reconciliation_status_and_open_items() -> None:
    def item(account: int, move_id: int, open_: str, number: str | bool, **amounts: str) -> dict:
        name = f"DOC/{move_id}"
        return line(
            account,
            "2026-12-01",
            **amounts,
            move_id=[move_id, name],
            move_name=name,
            amount_residual=Decimal(open_),
            reconciled=not Decimal(open_),
            matching_number=number,
            date_maturity=False,
        )

    lines = [
        item(RECEIVABLE["id"], 1, "60", "P1", debit="100"),
        item(RECEIVABLE["id"], 2, "0", "P1", credit="40"),
        item(PAYABLE["id"], 3, "-5", False, credit="5"),
    ]
    moves = [move(1, "out_invoice", "100"), move(3, "in_invoice", "5")]
    async with fake_odoo(lines, account_move=moves) as odoo:
        service = ReconciliationService(odoo)
        partial = await service.get_reconciliation_status(entry_id=1)
        none = await service.get_reconciliation_status(entry_id=3)
        open_items = await service.get_unreconciled()
    assert partial.lines[0].status == "partially reconciled"
    assert partial.lines[0].matched_with == ["DOC/2"]
    assert none.lines[0].status == "not reconciled"
    assert {i.entry for i in open_items.items} == {"DOC/1", "DOC/3"}
    assert open_items.total_open == Decimal("55.00")


async def test_dates_must_be_in_order() -> None:
    async with fake_odoo([]) as odoo:
        with pytest.raises(InvalidRequestError, match="after"):
            await InvoiceService(odoo).get_invoices(
                kind="customer", date_from=date(2026, 2, 1), date_to=date(2026, 1, 1)
            )
