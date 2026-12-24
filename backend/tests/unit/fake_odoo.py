"""A small in-memory Odoo: enough of domains, grouping and ordering to test the services."""

import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx

from app.services.odoo_client import OdooClient
from tests.conftest import make_settings

Record = dict[str, Any]

PKR, USD = [1, "PKR"], [2, "USD"]
MAIN = {
    "id": 1,
    "name": "Main Co",
    "currency_id": PKR,
    "fiscalyear_last_month": "6",
    "fiscalyear_last_day": 30,
}


def _account(id_: int, code: str, name: str, account_type: str, **extra: Any) -> Record:
    row = {"id": id_, "code": code, "name": name, "account_type": account_type}
    return row | {"company_ids": [1], "active": True, "reconcile": False} | extra


CASH = _account(10, "1010", "Cash", "asset_cash")
BANK = _account(11, "1020", "Bank", "asset_cash")
RECEIVABLE = _account(12, "1100", "Receivable", "asset_receivable", reconcile=True)
PAYABLE = _account(13, "2100", "Payable", "liability_payable", reconcile=True)
CAPITAL = _account(14, "3000", "Capital", "equity")
SALES = _account(15, "4000", "Sales", "income")
RENT = _account(20, "5010", "Rent", "expense")
ACCOUNTS = [CASH, BANK, RECEIVABLE, PAYABLE, CAPITAL, SALES, RENT]


def line(account: int, day: str, debit: str = "0", credit: str = "0", **extra: Any) -> Record:
    """A posted journal item; pass any field to override the defaults."""
    debit_, credit_ = Decimal(debit), Decimal(credit)
    name = next(a["name"] for a in ACCOUNTS if a["id"] == account)
    row = {
        "account_id": [account, name],
        "company_id": [1, "Main Co"],
        "journal_id": [1, "General"],
        "partner_id": False,
        "parent_state": "posted",
        "date": day,
        "debit": debit_,
        "credit": credit_,
        "balance": debit_ - credit_,
        "amount_currency": debit_ - credit_,
        "currency_id": PKR,
        "move_id": [1, "MISC/1"],
        "move_name": "MISC/1",
        "name": "",
        "ref": False,
    }
    return row | extra


def entry(day: str, debit_account: int, credit_account: int, amount: str) -> list[Record]:
    return [line(debit_account, day, debit=amount), line(credit_account, day, credit=amount)]


def _value(row: Record, path: str) -> Any:
    field, _, rest = path.partition(".")
    value = row[field]
    if rest:
        if field != "account_id":
            raise NotImplementedError(path)
        return next((a[rest] for a in ACCOUNTS if value and a["id"] == value[0]), None)
    return value[0] if isinstance(value, list) and field != "company_ids" else value


OPERATORS: dict[str, Callable[[Any, Any], bool]] = {
    "=": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "in": lambda a, b: bool(set(a) & set(b)) if isinstance(a, list) else a in b,
    "not in": lambda a, b: a not in b,
    "ilike": lambda a, b: bool(a) and b.lower() in a.lower(),
    "=ilike": lambda a, b: bool(a) and b.lower() == a.lower(),
    "=like": lambda a, b: a.startswith(b.rstrip("%")),
}


def _matches(row: Record, domain: list[Any]) -> bool:
    """Evaluate Odoo's prefix notation from the right; bare terms are joined with AND."""
    stack: list[bool] = []
    for token in reversed(domain):
        if token in ("|", "&"):
            left, right = stack.pop(), stack.pop()
            stack.append(left or right if token == "|" else left and right)
        else:
            field, operator, expected = token
            stack.append(OPERATORS[operator](_value(row, field), expected))
    return all(stack)


def _sorted(rows: list[Record], order: str) -> list[Record]:
    for term in reversed(order.split(",")):
        field, _, direction = term.strip().partition(" ")
        rows = sorted(rows, key=lambda r: _value(r, field), reverse=direction == "desc")
    return rows


def _grouped(rows: list[Record], groupby: list[str], aggregates: list[str]) -> list[Record]:
    groups: dict[str, list[Record]] = {}
    for row in rows:
        key = [_value(row, g) if "." in g else row[g] for g in groupby]
        groups.setdefault(json.dumps(key), []).append(row)
    if not groupby:
        groups = {"[]": rows}
    result = []
    for key_text, members in groups.items():
        group = dict(zip(groupby, json.loads(key_text), strict=True))
        for aggregate in aggregates:
            field = aggregate.removesuffix(":sum")
            total = sum((Decimal(m[field]) for m in members), Decimal()) if ":" in aggregate else 0
            group[aggregate] = len(members) if aggregate == "__count" else members and total
            group[aggregate] = group[aggregate] or (0 if aggregate == "__count" else False)
        result.append(group)
    return result


def _json(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(type(value))


def fake_odoo(
    lines: list[Record], companies: list[Record] | None = None, **tables: list[Record]
) -> OdooClient:
    """`tables` adds models by name with "." written as "_", such as account_move=[...]."""
    data: dict[str, list[Record]] = {
        "res.company": companies or [MAIN],
        "res.currency": [
            {"id": 1, "name": "PKR", "decimal_places": 2},
            {"id": 2, "name": "USD", "decimal_places": 2},
        ],
        "account.account": ACCOUNTS,
        "account.move.line": [{"id": n, **row} for n, row in enumerate(lines, 1)],
        "account.journal": [],
        "account.move": [],
        "account.payment": [],
    } | {name.replace("_", "."): rows for name, rows in tables.items()}

    def handle(request: httpx.Request) -> httpx.Response:
        _, model, method = request.url.path.rsplit("/", 2)
        return answer_read(data, model, method, json.loads(request.content))

    return OdooClient(make_settings(), transport=httpx.MockTransport(handle))


def answer_read(
    data: dict[str, list[Record]], model: str, method: str, body: Record
) -> httpx.Response:
    if method == "context_get":
        return httpx.Response(200, json={"uid": 7, "tz": "Asia/Karachi"})
    rows = [r for r in data[model] if _matches(r, body["domain"])]
    result: Any
    if method == "formatted_read_group":
        result = _grouped(rows, body["groupby"], body["aggregates"])
    elif method == "search_count":
        result = len(rows)
    else:
        start = body.get("offset") or 0
        stop = start + body["limit"] if body.get("limit") else None
        rows = _sorted(rows, body.get("order") or "id")[start:stop]
        result = [{f: r[f] for f in ("id", *body["fields"])} for r in rows]
    return httpx.Response(200, content=json.dumps(result, default=_json))
