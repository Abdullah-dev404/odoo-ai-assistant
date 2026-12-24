"""The base of every write operation.

`prepare` only reads: it checks the request against Odoo and describes the exact effect. `apply`
makes the change. Between the two lies the user's confirmation, and `prepare` runs once more just
before `apply`, so nothing is executed that differs from what the user saw.
"""

import asyncio
import hashlib
import json
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, ClassVar

from pydantic import BaseModel

from app.schemas.operations import Fact, OperationResult, Proposal, Value
from app.services.base import CompanyContext, Domain, OdooQueries, Row, escape_like
from app.services.errors import (
    InvalidRequestError,
    OdooError,
    OdooNotFoundError,
    OdooUnknownOutcomeError,
)

logger = logging.getLogger(__name__)

MOVE = "account.move"
LINE = "account.move.line"
# After a lost answer Odoo may still be working, so look a few times.
LOOKUP_DELAYS: Sequence[float] = (1, 3, 6)
MAX_CHOICES = 10
DRAFT_EFFECT = "Creates a draft in Odoo. It does not count in the books until it is posted."
OLD_DATE = timedelta(days=366)

TYPE_NAMES = {
    "entry": "Journal entry",
    "out_invoice": "Customer invoice",
    "out_refund": "Customer credit note",
    "out_receipt": "Sales receipt",
    "in_invoice": "Vendor bill",
    "in_refund": "Vendor credit note",
    "in_receipt": "Purchase receipt",
}


@dataclass(frozen=True)
class Prepared:
    company: CompanyContext
    proposal: Proposal
    plan: dict[str, Any] = field(default_factory=dict)  # the exact values `apply` will use

    def digest(self) -> str:
        content = {"proposal": self.proposal.model_dump(mode="json"), "plan": self.plan}
        return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


def facts(*pairs: tuple[str, Value | None]) -> list[Fact]:
    return [Fact(label=label, value=value) for label, value in pairs if value not in (None, "")]


def move_label(row: Row) -> str:
    """Drafts have no number yet."""
    return str(row["name"]) if row["name"] not in (False, "/") else f"draft #{row['id']}"


def command_ids(commands: Iterable[Any]) -> list[int]:
    """Record IDs from the link commands in an Odoo form preview."""
    return [int(command[1]) for command in commands or [] if command[0] == 4]


def command_names(commands: Iterable[Any]) -> list[str]:
    return [command[2]["display_name"] for command in commands or [] if command[0] == 4]


def _lock_date(value: Any) -> date | None:
    """Odoo writes "no lock" as year 1 without leading zeros."""
    if not value:
        return None
    year, month, day = (int(part) for part in str(value).split("-"))
    return date(year, month, day) if year > 1 else None


class Operation[R: BaseModel](OdooQueries, ABC):
    name: ClassVar[str]
    request_type: type[R]

    @abstractmethod
    async def prepare(self, request: R) -> Prepared:
        """Validate the request and describe its effect. Must not change anything."""

    @abstractmethod
    async def apply(self, prepared: Prepared) -> int:
        """Make the change and return the ID of the record it concerns."""

    @abstractmethod
    async def read_back(self, prepared: Prepared, record_id: int) -> OperationResult:
        """What Odoo holds now."""

    # --- Writing ---

    @staticmethod
    def write_context(company: CompanyContext, **extra: Any) -> dict[str, Any]:
        # Unlike the reports, never offer archived journals, taxes or accounts.
        return {"allowed_company_ids": [company.id], **extra}

    async def write(
        self,
        company: CompanyContext,
        model: str,
        method: str,
        ids: Sequence[int] = (),
        context: dict[str, Any] | None = None,
        **params: Any,
    ) -> Any:
        return await self._odoo.call(
            model, method, ids=ids, context=self.write_context(company, **(context or {})), **params
        )

    async def newest_id(self, company: CompanyContext, model: str) -> int:
        rows = await self.read(company, model, [], [], order="id desc", limit=1)
        return int(rows[0]["id"]) if rows else 0

    async def find_new(
        self, company: CompanyContext, model: str, after_id: int, match: Domain
    ) -> int:
        """The one record this integration user has just created, after a lost answer."""
        user_id = (await self._odoo.call("res.users", "context_get"))["uid"]
        domain = [["id", ">", after_id], ["create_uid", "=", user_id], *match]

        async def look() -> int | None:
            rows = await self.read(company, model, domain, [], limit=2)
            return int(rows[0]["id"]) if len(rows) == 1 else None

        return await self.settle(look)

    async def create(
        self, company: CompanyContext, model: str, values: dict[str, Any], match: Domain
    ) -> int:
        after_id = await self.newest_id(company, model)
        try:
            return int((await self.write(company, model, "create", vals_list=[values]))[0])
        except OdooUnknownOutcomeError:
            return await self.find_new(company, model, after_id, match)

    async def change(
        self,
        send: Callable[[], Awaitable[Any]],
        is_done: Callable[[], Awaitable[bool]],
    ) -> None:
        """Send a change to an existing record. After a lost answer, check the record itself."""
        try:
            await send()
        except OdooUnknownOutcomeError:

            async def look() -> int | None:
                return 1 if await is_done() else None

            await self.settle(look)

    @staticmethod
    async def settle(look: Callable[[], Awaitable[int | None]]) -> int:
        for delay in LOOKUP_DELAYS:
            await asyncio.sleep(delay)
            try:
                found = await look()
            except OdooError:
                continue
            if found is not None:
                logger.info("Confirmed a write whose answer was lost")
                return found
        raise OdooUnknownOutcomeError

    # --- Finding what the user named ---

    async def partner(
        self, company: CompanyContext, name: str | None, partner_id: int | None
    ) -> Row:
        if (name is None) == (partner_id is None):
            raise InvalidRequestError("Give either the partner's name or partner_id.")
        base: Domain = [["active", "=", True], ["company_id", "in", [False, company.id]]]
        fields = ["name", "city", "email"]
        if name is None:
            rows = await self.read(company, "res.partner", [["id", "=", partner_id], *base], fields)
            if not rows:
                raise OdooNotFoundError(f"No contact with ID {partner_id} exists.")
            return rows[0]
        for term in (["name", "=ilike", escape_like(name)], ["name", "ilike", escape_like(name)]):
            rows = await self.read(
                company, "res.partner", [term, *base], fields, limit=MAX_CHOICES + 1
            )
            if len(rows) == 1:
                return rows[0]
            if rows:
                choices = "; ".join(
                    f"{row['name']}{', ' + row['city'] if row['city'] else ''}"
                    f" (partner_id {row['id']})"
                    for row in rows[:MAX_CHOICES]
                )
                raise InvalidRequestError(f'Several contacts match "{name}": {choices}.')
        raise OdooNotFoundError(
            f'No contact named "{name}" exists. It must be created in Odoo first.'
        )

    async def account(self, company: CompanyContext, code: str) -> Row:
        domain = [
            ["code", "=", code],
            ["company_ids", "in", [company.id]],
            ["active", "=", True],
        ]
        return await self.one(
            company,
            "account.account",
            domain,
            ["code", "name", "account_type", "reconcile"],
            f"active account with code {code}",
        )

    async def journal(self, company: CompanyContext, types: Sequence[str], name: str | None) -> Row:
        """The named journal, or the only one of its kind."""
        rows = await self.read(
            company,
            "account.journal",
            [["type", "in", list(types)], ["company_id", "=", company.id], ["active", "=", True]],
            ["name", "code", "type"],
        )
        chosen = [
            row
            for row in rows
            if name is None
            or name.strip().casefold() in (row["name"].casefold(), row["code"].casefold())
        ]
        if len(chosen) == 1:
            return chosen[0]
        choices = ", ".join(row["name"] for row in rows) or "none"
        problem = "Choose a journal" if name is None else f'No single journal is called "{name}"'
        raise InvalidRequestError(f"{problem}. Available: {choices}.")

    async def check_lock_date(
        self, company: CompanyContext, day: date, journal_type: str = "general"
    ) -> None:
        fields = ["user_hard_lock_date", "user_fiscalyear_lock_date"]
        if journal_type in ("sale", "purchase"):
            fields.append(f"user_{journal_type}_lock_date")
        row = await self.one(company, "res.company", [["id", "=", company.id]], fields, "company")
        locks = [lock for name in fields if (lock := _lock_date(row[name]))]
        if locks and day <= max(locks):
            raise InvalidRequestError(
                f"The books of {company.name} are locked up to {max(locks)}, "
                f"so nothing can be dated {day}."
            )

    async def date_warnings(self, day: date) -> list[str]:
        today = await self.today()
        if day > today:
            return [f"The date {day} is in the future."]
        return [f"The date {day} is more than a year ago."] if today - day > OLD_DATE else []

    @staticmethod
    def exact(company: CompanyContext, amount: Decimal, currency_id: int | None = None) -> Decimal:
        """Refuse amounts finer than the currency instead of rounding them silently."""
        rounded = company.money(amount, currency_id)
        if rounded != amount:
            raise InvalidRequestError(f"{amount} has more decimals than the currency allows.")
        return rounded
