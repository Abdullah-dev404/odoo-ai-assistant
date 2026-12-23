import json
from datetime import date

import httpx
import pytest

from app.schemas.connection import ConnectionReport
from app.services.connection_service import check_connection, major_version
from app.services.odoo_client import OdooClient
from tests.conftest import make_settings

TODAY = date(2026, 12, 23)


async def run(
    *, groups: set[str], version: str = "20.0", reports: bool = True, expires: date | None = None
) -> ConnectionReport:
    def odoo(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/json/version":
            return httpx.Response(200, json={"version": version})
        body = json.loads(request.content)
        if path.endswith("context_get"):
            return httpx.Response(200, json={"uid": 7})
        if path.endswith("has_group"):
            assert body["ids"] == [7]
            return httpx.Response(200, json=body["group_ext_id"] in groups)
        if "res.company" in path:
            company = {"id": 1, "name": "Test Co", "currency_id": [2, "PKR"]}
            return httpx.Response(200, json=[company])
        return httpx.Response(200, json=[{"id": 3}] if reports else [])

    async with OdooClient(make_settings(), transport=httpx.MockTransport(odoo)) as client:
        return await check_connection(client, key_expires_on=expires, today=TODAY)


async def test_healthy_connection_has_no_warnings() -> None:
    report = await run(groups={"account.group_account_readonly"}, expires=date(2027, 3, 1))
    assert report.warnings == []
    assert report.can_read_accounting
    assert report.companies[0].currency == "PKR"


async def test_risky_setup_is_flagged() -> None:
    report = await run(
        groups={"base.group_system"}, version="19.0", reports=False, expires=date(2026, 12, 30)
    )
    text = " ".join(report.warnings)
    for expected in ("Built for Odoo 20", "no Accounting", "administrator", "Enterprise", "7 day"):
        assert expected in text


@pytest.mark.parametrize(("text", "major"), [("20.0", 20), ("saas~20.1", 20), ("19.0+e", 19)])
def test_major_version(text: str, major: int) -> None:
    assert major_version(text) == major
