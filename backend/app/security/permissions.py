"""What each role may do. Looking things up is open to everyone who can log in."""

from enum import StrEnum


class Role(StrEnum):
    VIEWER = "viewer"
    DRAFTER = "drafter"
    ACCOUNTANT = "accountant"


_DRAFTS = frozenset(
    {
        "create_customer_invoice",
        "create_vendor_bill",
        "update_invoice",
        "cancel_invoice",
        "create_journal_entry",
    }
)
_BOOKS = frozenset(
    {
        "post_journal_entry",
        "reverse_journal_entry",
        "register_customer_payment",
        "register_vendor_payment",
        "reconcile_transactions",
    }
)

# A new kind of change is allowed to nobody until it is listed here.
_CHANGES: dict[str, frozenset[str]] = {
    Role.VIEWER: frozenset(),
    Role.DRAFTER: _DRAFTS,
    Role.ACCOUNTANT: _DRAFTS | _BOOKS,
}

DESCRIPTIONS = {
    Role.VIEWER: "looks things up, changes nothing",
    Role.DRAFTER: "also creates, changes and cancels drafts",
    Role.ACCOUNTANT: "also posts, pays, reverses and reconciles",
}


def changes_allowed(role: str) -> frozenset[str]:
    """The operations a role may prepare and confirm. None for an unknown role."""
    return _CHANGES.get(role, frozenset())
