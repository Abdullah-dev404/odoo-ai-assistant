"""Verifies the Odoo connection: version, identity, permissions and available features."""

import re
from datetime import UTC, date, datetime

from app.schemas.connection import CompanyInfo, ConnectionReport
from app.services.errors import OdooConnectionError
from app.services.odoo_client import OdooClient

SUPPORTED_MAJOR = 20
KEY_WARNING_DAYS = 14
READ_GROUPS = ("account.group_account_readonly", "account.group_account_invoice")


def major_version(version: str) -> int:
    """Handles both "20.0" and Odoo Online's "saas~20.1" style."""
    match = re.match(r"(?:saas[~-])?(\d+)", version)
    if match is None:
        raise OdooConnectionError("Odoo reported a version that could not be understood.")
    return int(match.group(1))


async def check_connection(
    client: OdooClient, *, key_expires_on: date | None, today: date | None = None
) -> ConnectionReport:
    version = await client.server_version()
    user_id = int((await client.call("res.users", "context_get"))["uid"])

    async def in_group(group: str) -> bool:
        return bool(await client.call("res.users", "has_group", ids=[user_id], group_ext_id=group))

    can_read = any([await in_group(group) for group in READ_GROUPS])
    is_admin = await in_group("base.group_system")
    companies = await client.call(
        "res.company", "search_read", domain=[], fields=["name", "currency_id"], order="id"
    )
    reports = await client.call(
        "ir.module.module",
        "search_read",
        domain=[["name", "=", "account_reports"], ["state", "=", "installed"]],
        fields=["name"],
    )

    today = today or datetime.now(UTC).date()
    days_left = (key_expires_on - today).days if key_expires_on else None
    warnings = []
    if major_version(version) != SUPPORTED_MAJOR:
        warnings.append(f"Built for Odoo {SUPPORTED_MAJOR}; this server runs {version}.")
    if not can_read:
        warnings.append("The integration user has no Accounting access rights.")
    if is_admin:
        warnings.append(
            "The integration user is an Odoo administrator; use a dedicated user with "
            "Accounting rights only."
        )
    if not reports:
        warnings.append("Odoo's Enterprise accounting reports are not installed.")
    if days_left is None:
        warnings.append("ODOO_API_KEY_EXPIRES_ON is not set, so key expiry cannot be tracked.")
    elif days_left <= KEY_WARNING_DAYS:
        warnings.append(f"The Odoo API key expires in {days_left} day(s); create a new one.")

    return ConnectionReport(
        server_version=version,
        user_id=user_id,
        companies=[
            CompanyInfo(id=c["id"], name=c["name"], currency=c["currency_id"][1]) for c in companies
        ],
        can_read_accounting=can_read,
        is_administrator=is_admin,
        has_enterprise_reports=bool(reports),
        api_key_days_left=days_left,
        warnings=warnings,
    )
