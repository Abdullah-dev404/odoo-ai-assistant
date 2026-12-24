"""Proposals and their execution, against an in-memory Odoo."""

import json
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.schemas.operations import OperationResult
from app.services.errors import (
    InvalidRequestError,
    OdooError,
    OdooPermissionError,
    OdooUnknownOutcomeError,
    OperationNotAllowedError,
)
from app.services.odoo_client import OdooClient
from app.services.odoo_policy import WRITE_POLICY, Access
from app.services.operations import common, service
from app.services.operations.documents import DocumentLine, DocumentRequest
from app.services.operations.entries import EntryLine, EntryRequest, EntrySelection
from app.services.operations.payments import PaymentRequest
from app.services.operations.service import (
    InvalidSealError,
    OperationService,
    ProposalExpiredError,
    ProposalUsedError,
)
from tests.conftest import make_settings
from tests.unit.changing_odoo import ChangingOdoo

TOKEN = SecretStr("t" * 32)
RENT = EntryLine(account_code="5010", debit=Decimal("100.25"))
CASH = EntryLine(account_code="1010", credit=Decimal("100.25"))
ENTRY = EntryRequest(lines=[RENT, CASH], reference="R1", entry_date=date(2026, 12, 5))


@pytest.fixture
def books() -> ChangingOdoo:
    return ChangingOdoo()


@pytest.fixture
async def desk(
    books: ChangingOdoo, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[OperationService]:
    monkeypatch.setattr(common, "LOOKUP_DELAYS", (0, 0))
    async with books.client() as odoo:
        yield OperationService(odoo, TOKEN)


async def test_preparing_changes_nothing(books: ChangingOdoo, desk: OperationService) -> None:
    prepared = await desk.propose("create_journal_entry", ENTRY)
    assert books.writes == []
    assert prepared.proposal.lines[0]["debit"] == Decimal("100.25")
    await desk.execute(prepared.seal)
    assert [name for name, _ in books.writes] == ["account.move/create"]


async def test_a_journal_entry_is_created_as_shown_and_read_back(
    books: ChangingOdoo, desk: OperationService
) -> None:
    prepared = await desk.propose("create_journal_entry", ENTRY)
    result = await desk.execute(prepared.seal)
    assert (result.reference, result.status) == ("draft #1", "draft")
    values = books.writes[0][1]["vals_list"][0]
    lines = [command[2] for command in values["line_ids"]]
    assert [(row["account_id"], row["debit"], row["credit"]) for row in lines] == [
        (20, 100.25, 0),
        (10, 0, 100.25),
    ]
    assert all(row["tax_ids"] == [[6, 0, []]] for row in lines)
    assert values["date"] == "2026-12-05"


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        ([RENT, CASH.model_copy(update={"credit": Decimal(99)})], "does not balance"),
        ([RENT, CASH.model_copy(update={"account_code": "9999"})], "9999"),
        ([RENT, CASH.model_copy(update={"debit": Decimal(1)})], "either a debit or a credit"),
        ([RENT, CASH.model_copy(update={"credit": Decimal("100.255")})], "more decimals"),
        ([RENT, CASH.model_copy(update={"partner_name": "Nobody"})], "No contact"),
        ([RENT, CASH.model_copy(update={"partner_name": "ABC"})], "Several contacts match"),
    ],
)
async def test_invalid_entries_are_refused(
    books: ChangingOdoo, desk: OperationService, lines: list[EntryLine], message: str
) -> None:
    with pytest.raises(OdooError, match=message):
        await desk.propose("create_journal_entry", ENTRY.model_copy(update={"lines": lines}))
    assert books.writes == []


async def test_locked_dates_are_refused(books: ChangingOdoo, desk: OperationService) -> None:
    prepared = await desk.propose("create_journal_entry", ENTRY)
    books.tables["res.company"][0]["user_fiscalyear_lock_date"] = "2026-12-05"
    with pytest.raises(InvalidRequestError, match="locked up to 2026-12-05"):
        await desk.propose("create_journal_entry", ENTRY)
    with pytest.raises(InvalidRequestError, match="locked"):  # locked after it was prepared
        await desk.execute(prepared.seal)
    assert books.writes == []


async def test_a_vendor_bill_uses_odoos_calculation(
    books: ChangingOdoo, desk: OperationService
) -> None:
    line = DocumentLine(description="Chairs", unit_price=Decimal(50000))
    request = DocumentRequest(partner_name="abc company", lines=[line], reference="V-1")
    prepared = await desk.propose("create_vendor_bill", request)
    shown = {fact.label: fact.value for fact in prepared.proposal.facts}
    assert shown["Vendor"] == "ABC Company"
    assert (shown["Before tax"], shown["Tax"], shown["Total"]) == (50000, 7500, 57500)
    result = await desk.execute(prepared.seal)
    assert result.status == "draft" and not result.notes
    values = books.writes[0][1]["vals_list"][0]
    assert values["partner_id"] == 71 and values["move_type"] == "in_invoice"
    assert values["invoice_line_ids"][0][2]["tax_ids"] == [[6, 0, [2]]]
    with pytest.raises(InvalidRequestError, match="V-1 already exists"):
        await desk.propose("create_vendor_bill", request)


async def test_payments_are_checked_and_never_duplicated_silently(
    books: ChangingOdoo, desk: OperationService
) -> None:
    books.add_invoice(name="INV/1", total="300.00")
    pay = PaymentRequest(number="INV/1", amount=Decimal(100), payment_date=date(2026, 12, 6))
    with pytest.raises(InvalidRequestError, match="more than the 300.00 PKR"):
        await desk.propose(
            "register_customer_payment", pay.model_copy(update={"amount": Decimal(301)})
        )
    first = await desk.propose("register_customer_payment", pay)
    second = await desk.propose("register_customer_payment", pay)
    result = await desk.execute(first.seal)
    assert {fact.label: fact.value for fact in result.facts}["Still due on INV/1"] == 200
    with pytest.raises(OdooError, match="changed since"):  # the same payment, prepared twice
        await desk.execute(second.seal)
    again = await desk.propose("register_customer_payment", pay)
    assert "Possible duplicate" in again.proposal.warnings[0]
    assert len(books.tables["account.payment"]) == 1


async def test_a_seal_works_once_unaltered_and_in_time(
    books: ChangingOdoo, desk: OperationService, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = await desk.propose("create_journal_entry", ENTRY)
    payload, signature = prepared.seal.split(".")
    for forged in ("", "x", f"{payload}A.{signature}", f"{payload}.{'0' * 64}", "é.é"):
        with pytest.raises(InvalidSealError):
            await desk.execute(forged)
    async with books.client() as odoo:
        with pytest.raises(InvalidSealError):  # another installation's token
            await OperationService(odoo, SecretStr("u" * 32)).execute(prepared.seal)
    late = await desk.propose("create_journal_entry", ENTRY)
    await desk.execute(prepared.seal)
    with pytest.raises(ProposalUsedError):
        await desk.execute(prepared.seal)
    now = service.time.time()
    monkeypatch.setattr(service.time, "time", lambda: now + service.VALID_SECONDS + 1)
    with pytest.raises(ProposalExpiredError):
        await desk.execute(late.seal)
    assert len(books.writes) == 1


async def test_a_lost_answer_is_looked_up_or_reported_as_unknown(
    books: ChangingOdoo, desk: OperationService
) -> None:
    books.fail["account.move/create"] = "after"
    found = await desk.execute((await desk.propose("create_journal_entry", ENTRY)).seal)
    assert isinstance(found, OperationResult) and found.record_id == 1

    books.fail["account.move/create"] = "before"  # the request never reached Odoo
    other = ENTRY.model_copy(update={"reference": "R2"})
    with pytest.raises(OdooUnknownOutcomeError):
        await desk.execute((await desk.propose("create_journal_entry", other)).seal)
    assert len(books.writes) == 1


async def test_odoo_refuses_posting(books: ChangingOdoo, desk: OperationService) -> None:
    created = await desk.execute((await desk.propose("create_journal_entry", ENTRY)).seal)
    post = await desk.propose("post_journal_entry", EntrySelection(entry_id=created.record_id))
    books.fail["account.move/action_post"] = "refuse"
    with pytest.raises(OdooPermissionError):
        await desk.execute(post.seal)
    assert books.tables["account.move"][0]["state"] == "draft"


def test_the_allowlist_never_deletes_and_is_read_only_by_default() -> None:
    methods = {name for model in WRITE_POLICY.values() for name in model}
    assert "unlink" not in methods and "button_draft" not in methods
    writable = {
        model for model, rules in WRITE_POLICY.items() if Access.WRITE in set(rules.values())
    }
    assert writable == {
        "account.move",
        "account.move.line",
        "account.payment.register",
        "account.move.reversal",
    }


async def test_without_the_write_policy_nothing_is_sent() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(json.loads(request.content))

    async with OdooClient(make_settings(), transport=httpx.MockTransport(refuse)) as odoo:
        for method in ("create", "write", "action_post", "button_cancel", "unlink"):
            params: dict[str, Any] = {}
            with pytest.raises(OperationNotAllowedError):
                await odoo.call("account.move", method, **params)
