"""What a write operation shows before it runs (Proposal) and after (OperationResult)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from app.schemas.accounting import Company

Value = Decimal | date | str


class Fact(BaseModel):
    label: str
    value: Value


class Proposal(BaseModel):
    """Everything the user approves. Names and totals come from Odoo, not from the AI."""

    title: str
    effect: str
    company: Company
    facts: list[Fact]
    lines: list[dict[str, Value | None]] = []
    warnings: list[str] = []


class PreparedOperation(BaseModel):
    """Nothing has changed in Odoo. Only the user can confirm it, with the button."""

    proposal_id: str
    operation: str
    status: Literal["awaiting confirmation"] = "awaiting confirmation"
    expires_at: datetime
    proposal: Proposal
    seal: str


class OperationResult(BaseModel):
    record_id: int
    reference: str
    status: str
    facts: list[Fact] = []
    notes: list[str] = []


class Partner(BaseModel):
    id: int
    name: str
    email: str | None
    city: str | None
    is_customer: bool
    is_vendor: bool


class PartnerList(BaseModel):
    partners: list[Partner]
    truncated: bool


class Tax(BaseModel):
    name: str
    use: Literal["sale", "purchase"]
    rate: str
    included_in_price: bool


class TaxList(BaseModel):
    company: Company
    taxes: list[Tax]
