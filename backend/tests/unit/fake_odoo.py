"""A tiny in-memory Odoo that evaluates the domains the services send."""

import json
from decimal import Decimal
from typing import Any

import httpx

from app.services.odoo_client import OdooClient
from tests.conftest import make_settings

PKR = {
    "id": 1,
    "name": "Main Co",
    "currency_id": [1, "PKR"],
    "fiscalyear_last_month": "6",
    "fiscalyear_last_day": 30,
}
CASH = {
    "id": 10,
    "code": "1010",
    "name": "Cash",
    "account_type": "asset_cash",
    "include_initial_balance": True,
}
RENT = {
    "id": 20,
    "code": "5010",
    "name": "Rent",
    "account_type": "expense",
    "include_initial_balance": False,
}


def line(account: int, day: str, debit: str = "0", credit: str = "0", **extra: Any) -> dict:
    row = {"account_id": account, "company_id": 1, "parent_state": "posted", "date": day}
    return row | {"debit": Decimal(debit), "credit": Decimal(credit)} | extra


def _matches(row: dict, domain: list) -> bool:
    operators = {
        "=": lambda a, b: a == b,
        "in": lambda a, b: a in b,
        "<": lambda a, b: a < b,
        "<=": lambda a, b: a <= b,
        ">=": lambda a, b: a >= b,
    }
    return all(operators[op](row[field], value) for field, op, value in domain)


def fake_odoo(lines: list[dict], companies: list[dict] | None = None) -> OdooClient:
    def handle(request: httpx.Request) -> httpx.Response:
        _, model, method = request.url.path.rsplit("/", 2)
        body = json.loads(request.content)
        result: Any
        if model == "res.company":
            result = companies or [PKR]
        elif model == "res.users":
            result = {"uid": 7, "tz": "Asia/Karachi"}
        elif model == "res.currency":
            result = [{"id": 1, "decimal_places": 2}]
        elif model == "account.account":
            wanted = [t for t in body["domain"] if t[0] in ("id", "code")]
            result = [a for a in (CASH, RENT) if _matches(a, wanted)]
        else:
            assert (model, method) == ("account.move.line", "formatted_read_group")
            rows = [r for r in lines if _matches(r, body["domain"])]
            result = [
                {
                    "debit:sum": float(sum(r["debit"] for r in rows)) if rows else False,
                    "credit:sum": float(sum(r["credit"] for r in rows)) if rows else False,
                    "__count": len(rows),
                }
            ]
        return httpx.Response(200, json=result)

    return OdooClient(make_settings(), transport=httpx.MockTransport(handle))
