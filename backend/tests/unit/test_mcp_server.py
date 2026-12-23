from typing import Any

import httpx
import pytest
from mcp.client import Client
from starlette.testclient import TestClient

from app.config import McpSettings
from app.mcp.server import build_server, create_mcp_app
from app.services.odoo_client import OdooClient
from tests.conftest import make_settings
from tests.unit.fake_odoo import fake_odoo, line

TOKEN = "t" * 32

READ_TOOLS = {
    "get_accounting_context",
    "get_chart_of_accounts",
    "get_account_balance",
    "get_debit_credit_summary",
    "get_trial_balance",
    "get_profit_and_loss",
    "get_balance_sheet",
    "get_cash_balance",
    "get_bank_balance",
    "get_customer_balances",
    "get_vendor_balances",
    "get_journal_entries",
    "get_general_ledger",
    "get_account_transactions",
    "get_expense_summary",
    "get_customer_invoices",
    "get_vendor_bills",
    "get_overdue_invoices",
    "get_unpaid_invoices",
    "get_invoice_details",
    "get_customer_payments",
    "get_vendor_payments",
    "get_payment_status",
    "get_journal_entry",
    "get_unposted_journal_entries",
    "get_unreconciled_transactions",
    "get_reconciliation_status",
}


async def call(odoo: OdooClient, tool: str, arguments: dict[str, Any]) -> Any:
    async with odoo, Client(build_server(odoo)) as client:
        return await client.call_tool(tool, arguments)


async def test_registered_tools_are_described_read_only_and_strict() -> None:
    async with fake_odoo([]) as odoo, Client(build_server(odoo)) as client:
        tools = (await client.list_tools()).tools
    assert {tool.name for tool in tools} == READ_TOOLS
    for tool in tools:
        assert tool.description
        assert tool.annotations and tool.annotations.read_only_hint
        assert tool.input_schema["additionalProperties"] is False


async def test_amounts_travel_as_exact_strings() -> None:
    odoo = fake_odoo([line(10, "2026-12-05", debit="1234567.10")])
    result = await call(
        odoo,
        "get_account_balance",
        {"account_code": "1010", "date_from": "2026-12-01", "date_to": "2026-12-31"},
    )
    assert not result.is_error
    assert result.structured_content["total_debit"] == "1234567.10"


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"account_id": 10, "partner": "ACME"}, "Unknown argument(s)"),
        ({"account_id": 10, "date_from": "last month"}, "date"),
        ({"account_id": 999}, "[not_found]"),
        ({}, "[invalid_request]"),
    ],
)
async def test_bad_calls_return_an_error_the_ai_can_correct(
    arguments: dict[str, Any], message: str
) -> None:
    result = await call(fake_odoo([]), "get_account_balance", arguments)
    assert result.is_error
    assert message in result.content[0].text


async def test_unexpected_failures_are_masked() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"secret-internal": 1})

    odoo = OdooClient(make_settings(), transport=httpx.MockTransport(broken))
    result = await call(odoo, "get_chart_of_accounts", {})
    assert result.is_error
    assert "secret-internal" not in result.content[0].text


def test_http_requires_the_service_token() -> None:
    settings = McpSettings(
        _env_file=None,
        odoo_url="https://odoo.test",
        odoo_database="testdb",
        odoo_api_key="k",
        mcp_service_token=TOKEN,
        mcp_allowed_hosts="testserver",
    )
    ping = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    with TestClient(create_mcp_app(settings)) as client:
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}):
            assert client.post("/mcp", json=ping, headers=headers).status_code == 401
            assert client.get("/anything", headers=headers).status_code == 401
        good = {"Authorization": f"Bearer {TOKEN}"}
        assert client.get("/anything", headers=good).status_code == 404
        evil = {**good, "Host": "evil.test"}
        assert client.post("/mcp", json=ping, headers=evil).status_code == 421


def test_short_service_token_is_rejected() -> None:
    with pytest.raises(ValueError, match="mcp_service_token"):
        McpSettings(
            _env_file=None,
            odoo_url="https://odoo.test",
            odoo_database="d",
            odoo_api_key="k",
            mcp_service_token="short",
        )
