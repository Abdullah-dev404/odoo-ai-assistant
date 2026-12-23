"""Allowlist of Odoo models and methods. Anything not listed is never sent to Odoo."""

from collections.abc import Mapping
from enum import StrEnum

from app.services.errors import OperationNotAllowedError


class Access(StrEnum):
    READ = "read"
    WRITE = "write"


Policy = Mapping[str, Mapping[str, Access]]

_READ: Mapping[str, Access] = {
    "search_read": Access.READ,
    "search_count": Access.READ,
    "formatted_read_group": Access.READ,
}

# Read-only until Phase 8 adds the confirmed write operations.
DEFAULT_POLICY: Policy = {
    "res.users": {
        "context_get": Access.READ,
        "has_group": Access.READ,
        "search_read": Access.READ,
    },
    "ir.module.module": {"search_read": Access.READ},
    "res.company": _READ,
    "res.currency": _READ,
    "res.partner": _READ,
    "account.account": _READ,
    "account.journal": _READ,
    "account.move": _READ,
    "account.move.line": _READ,
    "account.payment": _READ,
    "account.bank.statement.line": _READ,
}

ALLOWED_CONTEXT_KEYS = frozenset({"lang", "tz", "allowed_company_ids", "active_test"})


def check(policy: Policy, model: str, method: str, context: Mapping[str, object]) -> Access:
    access = policy.get(model, {}).get(method)
    if access is None or not set(context) <= ALLOWED_CONTEXT_KEYS:
        raise OperationNotAllowedError
    return access
