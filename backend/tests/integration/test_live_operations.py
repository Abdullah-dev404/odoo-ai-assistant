"""Make every kind of change for real, through proposal and execution, and check what Odoo holds.

Runs only against a dedicated test database; see the README. It WRITES to that database.
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.schemas.operations import OperationResult, PreparedOperation
from app.services.errors import InvalidRequestError, OdooError, OdooNotFoundError
from app.services.odoo_client import OdooClient
from app.services.odoo_policy import WRITE_POLICY
from app.services.operations import common
from app.services.operations.documents import (
    DocumentLine,
    DocumentRequest,
    DocumentSelection,
    UpdateRequest,
)
from app.services.operations.entries import (
    EntryLine,
    EntryRequest,
    EntrySelection,
    ReverseRequest,
)
from app.services.operations.matching import ReconcileRequest
from app.services.operations.payments import PaymentRequest
from app.services.operations.service import (
    OperationService,
    ProposalChangedError,
    ProposalUsedError,
)
from tests.conftest import make_settings

URL, KEY = os.environ.get("ODOO_TEST_URL"), os.environ.get("ODOO_TEST_API_KEY")
READONLY_KEY = os.environ.get("ODOO_TEST_READONLY_API_KEY")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (URL and KEY), reason="ODOO_TEST_* not set"),
]
TOKEN = SecretStr("t" * 32)


class LosesAnswers(httpx.AsyncBaseTransport):
    """Odoo does the work, but the answer to the chosen method never arrives."""

    def __init__(self) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.lose: str | None = None
        self.sent: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        self.sent.append(method)
        response = await self.inner.handle_async_request(request)
        if method == self.lose:
            await response.aread()
            await response.aclose()
            raise httpx.ReadTimeout("lost", request=request)
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


def client_for(key: str | None, transport: httpx.AsyncBaseTransport | None = None) -> OdooClient:
    settings = make_settings(
        odoo_url=URL, odoo_database=os.environ.get("ODOO_TEST_DATABASE"), odoo_api_key=key
    )
    return OdooClient(settings, policy=WRITE_POLICY, transport=transport)


@pytest.fixture
def wire() -> LosesAnswers:
    return LosesAnswers()


@pytest.fixture
async def odoo(wire: LosesAnswers, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[OdooClient]:
    monkeypatch.setattr(common, "LOOKUP_DELAYS", (0, 0.2))
    async with client_for(KEY, wire) as client:
        yield client


@pytest.fixture
def service(odoo: OdooClient) -> OperationService:
    return OperationService(odoo, TOKEN)


@pytest.fixture
async def partner(odoo: OdooClient) -> int:
    """An existing vendor of the test database."""
    rows = await odoo.call(
        "account.move",
        "search_read",
        domain=[["move_type", "=", "in_invoice"], ["partner_id", "!=", False]],
        fields=["partner_id"],
        limit=1,
    )
    return int(rows[0]["partner_id"][0])


@pytest.fixture
async def bank(odoo: OdooClient) -> str:
    rows = await odoo.call(
        "account.journal", "search_read", domain=[["type", "=", "bank"]], fields=["code"], limit=1
    )
    return str(rows[0]["code"])


async def codes(odoo: OdooClient, account_type: str, count: int = 1) -> list[str]:
    rows = await odoo.call(
        "account.account",
        "search_read",
        domain=[["account_type", "=", account_type], ["active", "=", True]],
        fields=["code"],
        order="code",
        limit=count,
    )
    return [row["code"] for row in rows]


def fact(source: PreparedOperation | OperationResult, label: str) -> Any:
    found = source.proposal.facts if isinstance(source, PreparedOperation) else source.facts
    return next(item.value for item in found if item.label.startswith(label))


def bill(partner: int, amount: str, **extra: Any) -> DocumentRequest:
    lines = [DocumentLine(description="Paper", quantity=Decimal(3), unit_price=Decimal(amount))]
    values: dict[str, Any] = {"partner_id": partner, "lines": lines, "reference": unique()}
    return DocumentRequest(**(values | extra))


def unique() -> str:
    return f"IT-{uuid.uuid4().hex[:10]}"


async def run(service: OperationService, name: str, request: Any) -> OperationResult:
    return await service.execute((await service.propose(name, request)).seal)


async def move(odoo: OdooClient, record_id: int, *fields: str) -> dict[str, Any]:
    rows = await odoo.call(
        "account.move", "search_read", domain=[["id", "=", record_id]], fields=list(fields)
    )
    return dict(rows[0])


async def posted(service: OperationService, name: str, request: DocumentRequest) -> OperationResult:
    draft = await run(service, name, request)
    return await run(service, "post_journal_entry", EntrySelection(entry_id=draft.record_id))


async def test_a_bill_from_draft_to_paid(
    service: OperationService, odoo: OdooClient, partner: int, bank: str
) -> None:
    prepared = await service.propose("create_vendor_bill", bill(partner, "33.335"))
    total, untaxed = fact(prepared, "Total"), fact(prepared, "Before tax")
    assert untaxed + fact(prepared, "Tax") == total
    created = await service.execute(prepared.seal)
    assert created.status == "draft" and fact(created, "Total") == total and not created.notes

    selection = EntrySelection(entry_id=created.record_id)
    after = await run(service, "post_journal_entry", selection)
    assert after.status == "posted" and after.record_id == created.record_id
    with pytest.raises(InvalidRequestError, match="posted"):
        await service.propose("post_journal_entry", selection)

    pay = PaymentRequest(number=after.reference, amount=Decimal("40.00"), journal=bank)
    first = await run(service, "register_vendor_payment", pay)
    assert fact(first, "Amount") == Decimal("40.00")
    assert fact(first, "Still due") == total - 40
    rest = PaymentRequest(number=after.reference, journal=bank)
    prepared = await service.propose("register_vendor_payment", rest)
    assert fact(prepared, "Amount") == total - 40
    last = await service.execute(prepared.seal)
    assert fact(last, "Still due") == 0
    row = await move(odoo, created.record_id, "payment_state", "amount_residual")
    assert row["payment_state"] in ("paid", "in_payment") and row["amount_residual"] == 0
    with pytest.raises(InvalidRequestError, match="Nothing is due"):
        await service.propose("register_vendor_payment", rest)


async def test_foreign_currency_tax_and_due_date(
    service: OperationService, odoo: OdooClient, partner: int
) -> None:
    taxes = await odoo.call(
        "account.tax",
        "search_read",
        domain=[["type_tax_use", "=", "sale"], ["amount", ">", 0]],
        fields=["name"],
        limit=1,
    )
    expense = (await codes(odoo, "income"))[0]
    line = DocumentLine(
        description="Advice",
        quantity=Decimal("1.5"),
        unit_price=Decimal("99.99"),
        account_code=expense,
        taxes=[taxes[0]["name"]],
    )
    request = bill(
        partner,
        "1",
        lines=[line],
        currency="eur",
        invoice_date=date(2026, 12, 1),
        due_date=date(2027, 1, 15),
    )
    prepared = await service.propose("create_customer_invoice", request)
    assert fact(prepared, "Currency") == "EUR" and fact(prepared, "Tax") > 0
    assert fact(prepared, "Total in") != fact(prepared, "Total")
    assert prepared.proposal.lines[0]["account"].startswith(expense)  # type: ignore[union-attr]
    created = await service.execute(prepared.seal)
    assert not created.notes
    row = await move(odoo, created.record_id, "invoice_date_due", "currency_id", "invoice_date")
    assert row["invoice_date_due"] == "2027-01-15" and row["currency_id"][1] == "EUR"


async def test_change_and_cancel_a_draft(
    service: OperationService, odoo: OdooClient, partner: int
) -> None:
    created = await run(service, "create_vendor_bill", bill(partner, "10"))
    reference = unique()
    new_line = DocumentLine(description="Ink", unit_price=Decimal("77.70"), taxes=[])
    request = UpdateRequest(invoice_id=created.record_id, reference=reference, lines=[new_line])
    changed = await run(service, "update_invoice", request)
    assert fact(changed, "Total") == Decimal("77.70") and changed.status == "draft"
    assert (await move(odoo, created.record_id, "ref"))["ref"] == reference
    with pytest.raises(InvalidRequestError, match="Nothing would change"):
        same = UpdateRequest(invoice_id=created.record_id, reference=reference)
        await service.propose("update_invoice", same)

    selection = DocumentSelection(invoice_id=created.record_id)
    assert (await run(service, "cancel_invoice", selection)).status == "cancel"
    with pytest.raises(InvalidRequestError, match="already cancelled"):
        await service.propose("cancel_invoice", selection)


async def test_duplicate_bills_are_refused_or_flagged(
    service: OperationService, partner: int
) -> None:
    request = bill(partner, "12.34")
    twin = await service.propose("create_vendor_bill", request)
    await run(service, "create_vendor_bill", request)
    with pytest.raises(InvalidRequestError, match="already exists"):
        await service.propose("create_vendor_bill", request)
    with pytest.raises(OdooError):  # prepared earlier, but no longer valid
        await service.execute(twin.seal)
    other = request.model_copy(update={"reference": unique()})
    prepared = await service.propose("create_vendor_bill", other)
    assert any("Possible duplicate" in warning for warning in prepared.proposal.warnings)


async def test_journal_entry_post_reverse(service: OperationService, odoo: OdooClient) -> None:
    rent, cash = (await codes(odoo, "expense"))[0], (await codes(odoo, "asset_current"))[0]
    amount = Decimal("123.45")
    lines = [
        EntryLine(account_code=rent, debit=amount, description="Correction"),
        EntryLine(account_code=cash, credit=amount),
    ]
    reference = unique()
    created = await run(
        service, "create_journal_entry", EntryRequest(lines=lines, reference=reference)
    )
    assert created.status == "draft"
    items = await odoo.call(
        "account.move.line",
        "search_read",
        domain=[["move_id", "=", created.record_id]],
        fields=["debit", "credit"],
    )
    assert sorted((row["debit"], row["credit"]) for row in items) == [(0, amount), (amount, 0)]

    done = await run(service, "post_journal_entry", EntrySelection(entry_id=created.record_id))
    request = ReverseRequest(number=done.reference, reason="Test")
    reversal = await run(service, "reverse_journal_entry", request)
    assert reversal.status == "posted" and reversal.record_id != created.record_id
    row = await move(odoo, reversal.record_id, "reversed_entry_id")
    assert row["reversed_entry_id"][0] == created.record_id
    with pytest.raises(InvalidRequestError, match="already has a reversal"):
        await service.propose("reverse_journal_entry", request)


async def test_reversing_an_invoice_makes_a_draft_credit_note(
    service: OperationService, odoo: OdooClient, partner: int
) -> None:
    done = await posted(service, "create_vendor_bill", bill(partner, "20"))
    note = await run(service, "reverse_journal_entry", ReverseRequest(entry_id=done.record_id))
    assert note.status == "draft"
    row = await move(odoo, note.record_id, "move_type", "amount_total")
    original = await move(odoo, done.record_id, "amount_total")
    assert row["move_type"] == "in_refund" and row["amount_total"] == original["amount_total"]


async def test_reconcile_an_entry_with_a_bill(
    service: OperationService, odoo: OdooClient, partner: int
) -> None:
    done = await posted(service, "create_vendor_bill", bill(partner, "50"))
    payable = await odoo.call(
        "account.move.line",
        "search_read",
        domain=[
            ["move_id", "=", done.record_id],
            ["account_id.account_type", "=", "liability_payable"],
        ],
        fields=["account_id", "amount_residual"],
    )
    code = str(payable[0]["account_id"][1]).split()[0]
    other = (await codes(odoo, "asset_current"))[0]
    lines = [
        EntryLine(account_code=code, debit=Decimal(30), partner_id=partner),
        EntryLine(account_code=other, credit=Decimal(30)),
    ]
    entry = await run(
        service, "create_journal_entry", EntryRequest(lines=lines, reference=unique())
    )
    await run(service, "post_journal_entry", EntrySelection(entry_id=entry.record_id))
    counter = await odoo.call(
        "account.move.line",
        "search_read",
        domain=[["move_id", "=", entry.record_id], ["debit", ">", 0]],
        fields=["id"],
    )
    request = ReconcileRequest(line_ids=[payable[0]["id"], counter[0]["id"]])
    prepared = await service.propose("reconcile_transactions", request)
    assert fact(prepared, "Matched") == 30
    result = await service.execute(prepared.seal)
    assert result.status == "partially reconciled"
    assert fact(result, "Still open") == payable[0]["amount_residual"] + 30
    with pytest.raises(InvalidRequestError, match="not an open"):
        await service.propose("reconcile_transactions", request)


async def test_a_proposal_runs_once_and_only_on_unchanged_data(
    service: OperationService, partner: int
) -> None:
    created = await run(service, "create_vendor_bill", bill(partner, "5"))
    post = await service.propose("post_journal_entry", EntrySelection(entry_id=created.record_id))
    line = DocumentLine(description="More", unit_price=Decimal(9))
    await run(service, "update_invoice", UpdateRequest(invoice_id=created.record_id, lines=[line]))
    with pytest.raises(ProposalChangedError):
        await service.execute(post.seal)

    prepared = await service.propose("create_vendor_bill", bill(partner, "6"))
    results = await asyncio.gather(
        *(service.execute(prepared.seal) for _ in range(5)), return_exceptions=True
    )
    assert sum(isinstance(result, OperationResult) for result in results) == 1
    assert sum(isinstance(result, ProposalUsedError) for result in results) == 4


async def test_a_lost_answer_is_looked_up_and_never_sent_twice(
    service: OperationService, wire: LosesAnswers, partner: int, bank: str
) -> None:
    async def lose(method: str, name: str, request: Any) -> OperationResult:
        prepared = await service.propose(name, request)
        wire.lose, wire.sent = method, []
        try:
            result = await service.execute(prepared.seal)
        finally:
            wire.lose = None
        assert wire.sent.count(method) == 1
        return result

    created = await lose("create", "create_vendor_bill", bill(partner, "70"))
    assert created.status == "draft"
    selection = EntrySelection(entry_id=created.record_id)
    done = await lose("action_post", "post_journal_entry", selection)
    assert done.status == "posted" and done.record_id == created.record_id
    pay = PaymentRequest(invoice_id=created.record_id, amount=Decimal(11), journal=bank)
    payment = await lose("action_create_payments", "register_vendor_payment", pay)
    assert fact(payment, "Amount") == 11
    reverse = ReverseRequest(entry_id=created.record_id)
    note = await lose("refund_moves", "reverse_journal_entry", reverse)
    assert note.status == "draft"
    cancelled = await lose(
        "button_cancel", "cancel_invoice", DocumentSelection(invoice_id=note.record_id)
    )
    assert cancelled.status == "cancel"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"partner_id": 99999999}, "No contact"),
        ({"partner_id": None, "partner_name": "Nobody By This Name"}, "No contact"),
        ({"currency": "ZZZ"}, "active currency"),
        ({"journal": "Nowhere"}, "Available"),
        ({"due_date": date(2020, 1, 1)}, "due date"),
    ],
)
async def test_wrong_input_is_explained(
    service: OperationService, partner: int, change: dict[str, Any], message: str
) -> None:
    with pytest.raises((InvalidRequestError, OdooNotFoundError), match=message):
        await service.propose("create_vendor_bill", bill(partner, "1", **change))


@pytest.mark.skipif(not READONLY_KEY, reason="ODOO_TEST_READONLY_API_KEY not set")
async def test_a_read_only_key_cannot_change_anything(partner: int) -> None:
    async with client_for(READONLY_KEY) as client:
        service = OperationService(client, TOKEN)
        prepared = await service.propose("create_vendor_bill", bill(partner, "1"))
        with pytest.raises(OdooError, match="read-only"):
            await service.execute(prepared.seal)
