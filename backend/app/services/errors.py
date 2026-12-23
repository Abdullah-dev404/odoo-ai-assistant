"""Errors raised by the Odoo integration.

`user_message` is always safe to show. Odoo tracebacks and server faults never reach it.
"""


class OdooError(Exception):
    code = "odoo_error"
    default_message = "Odoo could not complete the request."

    def __init__(self, user_message: str | None = None) -> None:
        self.user_message = user_message or self.default_message
        super().__init__(self.user_message)


class OdooAuthenticationError(OdooError):
    code = "authentication_failed"
    default_message = (
        "Odoo rejected the API key. It may be wrong, revoked or expired; "
        "create a new key for the integration user and update the configuration."
    )


class OdooPermissionError(OdooError):
    code = "permission_denied"
    default_message = "The Odoo integration user does not have permission for this operation."


class OdooNotFoundError(OdooError):
    code = "not_found"
    default_message = "The requested record or feature does not exist in Odoo."


class OdooValidationError(OdooError):
    """Odoo's business rules refused the operation; its message is written for end users."""

    code = "validation_failed"
    default_message = "Odoo refused the operation because the data is not valid."


class OdooConnectionError(OdooError):
    code = "connection_failed"
    default_message = "Odoo could not be reached. Please try again shortly."


class OdooServerError(OdooError):
    code = "server_error"
    default_message = "Odoo reported an internal error."


class OdooUnknownOutcomeError(OdooError):
    """A write was sent but no usable answer came back: it may or may not have been applied."""

    code = "unknown_outcome"
    default_message = (
        "Odoo did not confirm the operation, so it may or may not have been applied. "
        "Check Odoo before trying again."
    )


class OperationNotAllowedError(OdooError):
    """Blocked by our own allowlist; nothing was sent to Odoo."""

    code = "operation_not_allowed"
    default_message = "This operation is not supported by the assistant."


class InvalidRequestError(OdooError):
    """The request is incomplete, ambiguous or contradictory; the message says what to fix."""

    code = "invalid_request"
    default_message = "The request is not valid."
