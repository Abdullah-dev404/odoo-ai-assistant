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

# What the server may do unless ODOO_ALLOW_WRITES is on.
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
    "account.tax": _READ,
    "account.move": _READ,
    "account.move.line": _READ,
    "account.payment": _READ,
    "account.bank.statement.line": _READ,
}

# Only the confirmed operations in app/services/operations use these.
# `onchange` computes a form without saving it. Deleting (`unlink`) is deliberately absent.
WRITE_POLICY: Policy = {
    **DEFAULT_POLICY,
    "account.move": {
        **_READ,
        "onchange": Access.READ,
        "create": Access.WRITE,
        "write": Access.WRITE,
        "action_post": Access.WRITE,
        "button_cancel": Access.WRITE,
    },
    "account.move.line": {**_READ, "onchange": Access.READ, "reconcile": Access.WRITE},
    "account.payment.register": {"create": Access.WRITE, "action_create_payments": Access.WRITE},
    "account.move.reversal": {"create": Access.WRITE, "refund_moves": Access.WRITE},
}

ALLOWED_CONTEXT_KEYS = frozenset(
    {
        "lang",
        "tz",
        "allowed_company_ids",
        "active_test",
        "default_move_type",
        "active_model",
        "active_ids",
    }
)


def check(policy: Policy, model: str, method: str, context: Mapping[str, object]) -> Access:
    access = policy.get(model, {}).get(method)
    if access is None or not set(context) <= ALLOWED_CONTEXT_KEYS:
        raise OperationNotAllowedError
    return access
