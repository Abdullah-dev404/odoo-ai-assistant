"""Prepares proposals and executes confirmed ones.

A proposal is sealed: signed together with its request and a digest of what the user was shown.
Only a sealed proposal can be executed, once, until it expires, and only while Odoo still gives
exactly the same result for it.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, SecretStr

from app.schemas.operations import OperationResult, PreparedOperation
from app.services.errors import OdooError, OdooUnknownOutcomeError
from app.services.odoo_client import OdooClient
from app.services.operations.common import Operation
from app.services.operations.documents import (
    CancelInvoice,
    CreateCustomerInvoice,
    CreateVendorBill,
    UpdateInvoice,
)
from app.services.operations.entries import (
    CreateJournalEntry,
    PostJournalEntry,
    ReverseJournalEntry,
)
from app.services.operations.matching import ReconcileTransactions
from app.services.operations.payments import RegisterCustomerPayment, RegisterVendorPayment

logger = logging.getLogger(__name__)

VALID_SECONDS = 15 * 60
OPERATIONS: tuple[type[Operation[Any]], ...] = (
    CreateCustomerInvoice,
    CreateVendorBill,
    UpdateInvoice,
    CancelInvoice,
    CreateJournalEntry,
    PostJournalEntry,
    ReverseJournalEntry,
    RegisterCustomerPayment,
    RegisterVendorPayment,
    ReconcileTransactions,
)


class InvalidSealError(OdooError):
    code = "invalid_proposal"
    default_message = "This proposal is not valid. Ask for it again."


class ProposalExpiredError(OdooError):
    code = "proposal_expired"
    default_message = "This proposal has expired. Nothing was changed. Ask for it again."


class ProposalUsedError(OdooError):
    code = "proposal_used"
    default_message = "This proposal was already executed."


class ProposalChangedError(OdooError):
    code = "proposal_changed"
    default_message = (
        "The data in Odoo has changed since this was prepared, so nothing was done. "
        "Ask for it again to see the current values."
    )


class OperationService:
    def __init__(self, odoo: OdooClient, service_token: SecretStr) -> None:
        self._operations = {kind.name: kind(odoo) for kind in OPERATIONS}
        self._key = hmac.digest(
            service_token.get_secret_value().encode(), b"proposal-seal", hashlib.sha256
        )
        self._lock = asyncio.Lock()  # one change at a time, so that checks stay true
        self._used: dict[str, float] = {}

    async def propose(self, name: str, request: BaseModel) -> PreparedOperation:
        prepared = await self._operations[name].prepare(request)
        expires = int(time.time()) + VALID_SECONDS
        proposal_id = str(uuid.uuid4())
        content = {
            "id": proposal_id,
            "operation": name,
            "request": request.model_dump(mode="json"),
            "digest": prepared.digest(),
            "expires": expires,
        }
        return PreparedOperation(
            proposal_id=proposal_id,
            operation=name,
            expires_at=datetime.fromtimestamp(expires, UTC),
            proposal=prepared.proposal,
            seal=self._seal(content),
        )

    async def execute(self, seal: str) -> OperationResult:
        content = self._open(seal)
        operation = self._operations[content["operation"]]
        async with self._lock:
            now = time.time()
            if now >= content["expires"]:
                raise ProposalExpiredError
            self._used = {key: end for key, end in self._used.items() if end > now}
            if content["id"] in self._used:
                raise ProposalUsedError
            prepared = await operation.prepare(
                operation.request_type.model_validate(content["request"])
            )
            if prepared.digest() != content["digest"]:
                raise ProposalChangedError
            self._used[content["id"]] = content["expires"]
            try:
                record_id = await operation.apply(prepared)
            except OdooError:
                raise
            except Exception as exc:
                logger.exception("Unexpected failure while executing %s", operation.name)
                raise OdooUnknownOutcomeError from exc
            logger.info("Executed %s: record %s", operation.name, record_id)
            try:
                return await operation.read_back(prepared, record_id)
            except Exception:
                logger.exception("Could not read back %s", operation.name)
                return OperationResult(
                    record_id=record_id,
                    reference=f"#{record_id}",
                    status="done",
                    notes=["It was done, but the result could not be read back. Check it in Odoo."],
                )

    def _sign(self, payload: bytes) -> str:
        return hmac.new(self._key, payload, hashlib.sha256).hexdigest()

    def _seal(self, content: dict[str, Any]) -> str:
        payload = base64.urlsafe_b64encode(json.dumps(content).encode())
        return f"{payload.decode()}.{self._sign(payload)}"

    def _open(self, seal: str) -> dict[str, Any]:
        payload, _, signature = seal.rpartition(".")
        if not payload.isascii() or not hmac.compare_digest(
            self._sign(payload.encode()).encode(), signature.encode()
        ):
            raise InvalidSealError
        content: dict[str, Any] = json.loads(base64.urlsafe_b64decode(payload))
        return content
