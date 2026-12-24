"""An in-memory Odoo that also carries out the few writes the operations make."""

import json
from decimal import Decimal
from typing import Any, Literal

import httpx

from app.services.odoo_client import OdooClient
from app.services.odoo_policy import WRITE_POLICY
from tests.conftest import make_settings
from tests.unit.fake_odoo import ACCOUNTS, MAIN, PKR, Record, answer_read

TAX = Decimal("0.15")
NO_LOCK = "1-01-01"
LOCKS = ("hard", "fiscalyear", "sale", "purchase")


class ChangingOdoo:
    def __init__(self) -> None:
        journals = [(1, "Misc", "MISC", "general"), (2, "Bills", "BILL", "purchase")]
        journals += [(3, "Bank", "BNK", "bank"), (4, "Sales", "INV", "sale")]
        partners = [(71, "ABC Company"), (72, "ABC Trading")]
        self.tables: dict[str, list[Record]] = {
            "res.company": [MAIN | {f"user_{lock}_lock_date": NO_LOCK for lock in LOCKS}],
            "res.currency": [{"id": 1, "name": "PKR", "decimal_places": 2, "active": True}],
            "res.partner": [
                {"id": i, "name": n, "city": "Lahore", "email": False}
                | {"active": True, "company_id": False}
                for i, n in partners
            ],
            "account.account": ACCOUNTS,
            "account.journal": [
                {"id": i, "name": n, "code": c, "type": t, "company_id": [1, ""], "active": True}
                for i, n, c, t in journals
            ],
            "account.move": [],
            "account.move.line": [],
            "account.payment": [],
        }
        self.writes: list[tuple[str, dict[str, Any]]] = []
        # What goes wrong: answer lost after or before the change, or refused.
        self.fail: dict[str, Literal["after", "before", "refuse"]] = {}
        self._wizard: Record = {}

    def client(self) -> OdooClient:
        transport = httpx.MockTransport(self._handle)
        return OdooClient(make_settings(), policy=WRITE_POLICY, transport=transport)

    def add_invoice(self, name: str, total: str, move_type: str = "out_invoice") -> Record:
        return self._add_move(
            {"move_type": move_type, "partner_id": 71, "journal_id": 4, "date": "2026-12-01"},
            Decimal(total),
            name=name,
            state="posted",
        )

    def _add_move(self, values: Record, total: Decimal, **extra: Any) -> Record:
        partner = values.get("partner_id")
        row = {
            "id": len(self.tables["account.move"]) + 1,
            "name": False,
            "state": "draft",
            "move_type": values["move_type"],
            "company_id": [1, "Main Co"],
            "create_uid": [7, "bot"],
            "partner_id": [partner, "ABC Company"] if partner else False,
            "journal_id": [values["journal_id"], "Journal"],
            "currency_id": PKR,
            "date": values.get("date") or values["invoice_date"],
            "invoice_date": values.get("invoice_date") or False,
            "invoice_date_due": values.get("invoice_date") or False,
            "ref": values.get("ref") or False,
            "amount_total": total,
            "amount_total_signed": total,
            "amount_residual": total,
            "payment_state": "not_paid",
            "duplicated_ref_ids": [],
        } | extra
        self.tables["account.move"].append(row)
        return row

    def _handle(self, request: httpx.Request) -> httpx.Response:
        _, model, method = request.url.path.rsplit("/", 2)
        body = json.loads(request.content, parse_float=Decimal)
        name = f"{model}/{method}"
        if method == "onchange":
            return self._json(self._preview(model, body))
        if method not in ("create", "action_post", "action_create_payments"):
            return answer_read(self.tables, model, method, body)
        problem = self.fail.pop(name, None)
        if problem == "before":
            raise httpx.ReadTimeout("lost", request=request)
        if problem == "refuse":
            error = {"name": "odoo.exceptions.AccessError", "message": "no", "arguments": ["no"]}
            return httpx.Response(403, json=error)
        self.writes.append((name, json.loads(request.content)))
        result = self._write(name, body)
        if problem == "after":
            raise httpx.ReadTimeout("lost", request=request)
        return self._json(result)

    @staticmethod
    def _json(value: Any) -> httpx.Response:
        return httpx.Response(200, content=json.dumps(value, default=float))

    def _write(self, name: str, body: Record) -> Any:
        if name == "account.move/create":
            values = body["vals_list"][0]
            if values["move_type"] != "entry":
                total = self._totals(values["invoice_line_ids"])[0] * (1 + TAX)
                return [self._add_move(values, total)["id"]]
            total = sum((Decimal(line[2]["debit"]) for line in values["line_ids"]), Decimal())
            move = self._add_move(values, total)
            names = {a["id"]: f"{a['code']} {a['name']}" for a in ACCOUNTS}
            self.tables["account.move.line"] += [
                {
                    "id": 100 * move["id"] + n,
                    "move_id": [move["id"], ""],
                    "account_id": [line["account_id"], names[line["account_id"]]],
                    "partner_id": False,
                    "name": line["name"],
                    "debit": Decimal(line["debit"]),
                    "credit": Decimal(line["credit"]),
                }
                for n, (_, _, line) in enumerate(values["line_ids"])
            ]
            return [move["id"]]
        if name == "account.move/action_post":
            for move in self.tables["account.move"]:
                if move["id"] in body["ids"]:
                    move["state"], move["name"] = "posted", f"MISC/{move['id']}"
            return False
        if name == "account.payment.register/create":
            self._wizard = body["vals_list"][0] | {"move": body["context"]["active_ids"][0]}
            return [1]
        assert name == "account.payment.register/action_create_payments"
        wizard = self._wizard
        move = next(m for m in self.tables["account.move"] if m["id"] == wizard["move"])
        move["amount_residual"] -= Decimal(wizard["amount"])
        payment = {
            "id": len(self.tables["account.payment"]) + 1,
            "name": "PAY/1",
            "state": "paid",
            "company_id": [1, "Main Co"],
            "create_uid": [7, "bot"],
            "partner_id": move["partner_id"],
            "amount": Decimal(wizard["amount"]),
            "currency_id": PKR,
            "date": wizard["payment_date"],
        }
        self.tables["account.payment"].append(payment)
        return {"res_id": payment["id"]}

    @staticmethod
    def _totals(commands: list[Any]) -> list[Decimal]:
        subtotals = [Decimal(c[2]["quantity"]) * Decimal(c[2]["price_unit"]) for c in commands]
        return [sum(subtotals, Decimal()), *subtotals]

    def _preview(self, model: str, body: Record) -> Record:
        """What Odoo's form would show: account 5010, a 15% tax, and earlier bills like this."""
        values = body["values"]
        rent = {"id": 20, "display_name": "5010 Rent"}
        taxes = [[4, 2, {"id": 2, "display_name": "15%"}]]
        if model == "account.move.line":
            return {"value": {"account_id": rent, "tax_ids": taxes}}
        if values["move_type"] == "entry":
            return {"value": {"journal_id": {"id": 1, "display_name": "Misc"}}}
        total, *subtotals = self._totals(values["invoice_line_ids"])
        same = [
            [4, m["id"], {"id": m["id"], "display_name": "x"}]
            for m in self.tables["account.move"]
            if m["ref"] == values["ref"]
        ]
        tax = total * TAX
        return {
            "value": {
                "currency_id": {"id": 1, "display_name": "PKR"},
                "journal_id": {"id": 2, "display_name": "Bills"},
                "date": values["invoice_date"],
                "invoice_date_due": values["invoice_date"],
                "tax_totals": {
                    "base_amount_currency": total,
                    "tax_amount_currency": tax,
                    "total_amount_currency": total + tax,
                    "total_amount": total + tax,
                },
                "duplicated_ref_ids": same,
                "invoice_line_ids": [
                    [0, c[1], {"account_id": rent, "tax_ids": taxes, "price_subtotal": subtotal}]
                    for c, subtotal in zip(values["invoice_line_ids"], subtotals, strict=True)
                ],
            }
        }
