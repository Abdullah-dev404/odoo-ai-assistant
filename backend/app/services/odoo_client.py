"""Async client for Odoo's External JSON-2 API (Odoo 19+).

Each call runs in its own Odoo transaction. Reads are retried on transient failures. Writes
are never retried: once sent, a lost answer raises OdooUnknownOutcomeError so that the caller
looks for the record instead of creating it twice.
"""

import asyncio
import json
import logging
import time
from collections.abc import Mapping, Sequence
from decimal import Decimal
from types import TracebackType
from typing import Any, Self

import httpx

from app.config import OdooSettings
from app.services import odoo_policy
from app.services.errors import (
    OdooAuthenticationError,
    OdooConnectionError,
    OdooError,
    OdooNotFoundError,
    OdooPermissionError,
    OdooServerError,
    OdooUnknownOutcomeError,
    OdooValidationError,
)
from app.services.odoo_policy import DEFAULT_POLICY, Access, Policy

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
TRANSIENT_STATUSES = frozenset({429, 502, 503, 504})
MAX_MESSAGE_LENGTH = 500

# Failures that happen before the request leaves this machine.
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class OdooClient:
    def __init__(
        self,
        settings: OdooSettings,
        *,
        policy: Policy = DEFAULT_POLICY,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_delay: float = 0.5,
    ) -> None:
        self._policy = policy
        self._retry_delay = retry_delay
        self._http = httpx.AsyncClient(
            base_url=settings.odoo_url,
            timeout=settings.odoo_timeout_seconds,
            transport=transport,
            follow_redirects=False,  # never forward the API key to another host
            headers={
                "Authorization": f"bearer {settings.odoo_api_key.get_secret_value()}",
                "X-Odoo-Database": settings.odoo_database,
                "User-Agent": "odoo-ai-assistant",
            },
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def server_version(self) -> str:
        """Odoo's version string, e.g. "20.0". Sent without the API key: the route is public."""
        try:
            response = await self._http.get("/json/version", headers={"Authorization": ""})
            response.raise_for_status()
            version = response.json()["version"]
        except httpx.TransportError:
            raise OdooConnectionError from None
        except (httpx.HTTPStatusError, ValueError, KeyError, TypeError):
            raise OdooConnectionError(
                "The server did not answer like Odoo 19 or later; check ODOO_URL."
            ) from None
        return str(version)

    async def call(
        self,
        model: str,
        method: str,
        *,
        ids: Sequence[int] = (),
        context: Mapping[str, Any] | None = None,
        **params: Any,
    ) -> Any:
        """Call an allowlisted public method. JSON numbers with decimals become Decimal."""
        context = dict(context or {})
        access = odoo_policy.check(self._policy, model, method, context)
        body: dict[str, Any] = {**params, "context": context}
        if ids:
            body["ids"] = list(ids)

        attempts = MAX_ATTEMPTS if access is Access.READ else 1
        for attempt in range(1, attempts + 1):
            started = time.monotonic()
            error: OdooError
            try:
                response = await self._http.post(f"/json/2/{model}/{method}", json=body)
            except NOT_SENT:
                error, transient, outcome = OdooConnectionError(), True, "not sent"
            except httpx.TransportError:
                error = (
                    OdooConnectionError() if access is Access.READ else OdooUnknownOutcomeError()
                )
                transient, outcome = True, "no answer"
            else:
                outcome = str(response.status_code)
                if response.status_code == httpx.codes.OK:
                    self._log(model, method, outcome, started)
                    return self._decode(response, access)
                error = self._to_error(response, access)
                transient = response.status_code in TRANSIENT_STATUSES
            self._log(model, method, outcome, started)
            if not transient or attempt == attempts:
                raise error
            await asyncio.sleep(self._retry_delay * 2 ** (attempt - 1))
        raise AssertionError("unreachable")

    @staticmethod
    def _log(model: str, method: str, outcome: str, started: float) -> None:
        # Never log bodies: they hold accounting data.
        elapsed = (time.monotonic() - started) * 1000
        logger.info("odoo %s.%s -> %s in %.0f ms", model, method, outcome, elapsed)

    @staticmethod
    def _decode(response: httpx.Response, access: Access) -> Any:
        try:
            return json.loads(response.content, parse_float=Decimal)
        except ValueError:
            raise (
                OdooServerError("Odoo returned an unreadable answer.")
                if access is Access.READ
                else OdooUnknownOutcomeError()
            ) from None

    @staticmethod
    def _to_error(response: httpx.Response, access: Access) -> OdooError:
        """Map Odoo's {name, message, debug} error body; `debug` (a traceback) is dropped."""
        status = response.status_code
        try:
            payload = json.loads(response.content)
        except ValueError:
            payload = None
        payload = payload if isinstance(payload, dict) else {}
        name = str(payload.get("name", ""))
        message = str(payload.get("message", "")).strip()[:MAX_MESSAGE_LENGTH] or None

        if status == 401:
            return OdooAuthenticationError()
        if name.endswith("ReadOnlySqlTransaction"):
            return OdooPermissionError("The configured Odoo API key is read-only.")
        if name.endswith("AccessError") or status == 403:
            return OdooPermissionError()
        if name.endswith("MissingError") or status == 404:
            return OdooNotFoundError()
        if name.startswith("odoo.exceptions."):
            return OdooValidationError(message)  # UserError family: written for end users
        if status in TRANSIENT_STATUSES:
            # A proxy may answer 502-504 while Odoo is still processing the request.
            if access is Access.WRITE and status != 429:
                return OdooUnknownOutcomeError()
            return OdooConnectionError()
        if 300 <= status < 400:
            return OdooConnectionError("Odoo redirected the request; check ODOO_URL.")
        if status == 422:
            return OdooServerError("Odoo did not accept the parameters of this request.")
        return OdooServerError()
