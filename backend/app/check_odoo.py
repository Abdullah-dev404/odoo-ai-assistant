"""Check the configured Odoo connection: python -m app.check_odoo"""

import asyncio
import sys

from pydantic import ValidationError

from app.config import get_settings
from app.schemas.connection import ConnectionReport
from app.services.connection_service import check_connection
from app.services.errors import OdooError
from app.services.odoo_client import OdooClient


async def _run() -> ConnectionReport:
    settings = get_settings()
    async with OdooClient(settings) as client:
        return await check_connection(client, key_expires_on=settings.odoo_api_key_expires_on)


def main() -> int:
    try:
        report = asyncio.run(_run())
    except ValidationError as exc:
        print("Configuration is incomplete or invalid:")
        for error in exc.errors(include_input=False):
            name = ".".join(str(part) for part in error["loc"]).upper() or "SETTINGS"
            print(f"  {name}: {error['msg']}")
        return 2
    except OdooError as exc:
        print(f"Connection failed: {exc.user_message}")
        return 1

    print(f"Connected to Odoo {report.server_version} as user #{report.user_id}")
    for company in report.companies:
        print(f"  Company #{company.id}: {company.name} ({company.currency})")
    print(f"  Accounting access:  {'yes' if report.can_read_accounting else 'no'}")
    print(f"  Enterprise reports: {'yes' if report.has_enterprise_reports else 'no'}")
    for warning in report.warnings:
        print(f"  Warning: {warning}")
    return 0 if report.can_read_accounting else 1


if __name__ == "__main__":
    sys.exit(main())
