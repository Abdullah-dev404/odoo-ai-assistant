"""Reconcile open receivable, payable and other reconcilable items with each other."""

from pydantic import BaseModel, Field

from app.schemas.operations import OperationResult, Proposal
from app.services.base import Row, name_of, total
from app.services.errors import InvalidRequestError, OdooNotFoundError
from app.services.operations.common import LINE, Operation, Prepared, facts


class ReconcileRequest(BaseModel):
    line_ids: list[int] = Field(min_length=2, max_length=50)
    company_id: int | None = None


class ReconcileTransactions(Operation[ReconcileRequest]):
    name = "reconcile_transactions"
    request_type = ReconcileRequest

    async def prepare(self, request: ReconcileRequest) -> Prepared:
        company = await self.company(request.company_id)
        ids = sorted(set(request.line_ids))
        rows = await self.read(
            company,
            LINE,
            [["id", "in", ids], ["company_id", "=", company.id]],
            [
                "move_name",
                "date",
                "account_id",
                "partner_id",
                "parent_state",
                "reconciled",
                "amount_residual",
                "currency_id",
            ],
        )
        missing = sorted(set(ids) - {row["id"] for row in rows})
        if missing:
            raise OdooNotFoundError(f"No journal items with these IDs exist: {missing}.")
        accounts = {row["account_id"][0]: row["account_id"][1] for row in rows}
        if len(accounts) != 1:
            raise InvalidRequestError(
                f"All items must be on one account, not on {', '.join(accounts.values())}."
            )
        account_id, account = next(iter(accounts.items()))
        setting = await self.one(
            company, "account.account", [["id", "=", account_id]], ["reconcile"], "account"
        )
        if not setting["reconcile"]:
            raise InvalidRequestError(f"{account} does not allow reconciliation.")
        for row in rows:
            if row["parent_state"] != "posted" or row["reconciled"]:
                raise InvalidRequestError(f"{row['move_name']} is not an open, posted item.")
        open_amounts = [company.money(row["amount_residual"]) for row in rows]
        debit = total(amount for amount in open_amounts if amount > 0)
        credit = -total(amount for amount in open_amounts if amount < 0)
        if not debit or not credit:
            raise InvalidRequestError(
                "Reconciling needs both a debit item (such as an invoice) and a credit item "
                "(such as a payment)."
            )
        warnings = []
        if len({row["partner_id"] and row["partner_id"][0] for row in rows}) > 1:
            warnings.append("The items belong to different partners.")
        if any(row["currency_id"][0] != company.currency_id for row in rows):
            warnings.append(
                "Items in a foreign currency are included. Odoo may also post an exchange "
                "difference."
            )
        return Prepared(
            company,
            Proposal(
                title="Reconcile transactions",
                effect="Matches these items with each other. Amounts in the books do not change.",
                company=company.info,
                facts=facts(
                    ("Account", account),
                    (f"Matched ({company.currency})", min(debit, credit)),
                    (f"Left open ({company.currency})", abs(debit - credit)),
                ),
                lines=[
                    {
                        "date": row["date"],
                        "entry": row["move_name"],
                        "partner": name_of(row["partner_id"]),
                        "open_amount": amount,
                    }
                    for row, amount in zip(rows, open_amounts, strict=True)
                ],
                warnings=warnings,
            ),
            {"ids": ids, "open": [str(amount) for amount in open_amounts]},
        )

    async def _items(self, prepared: Prepared) -> list[Row]:
        return await self.read(
            prepared.company,
            LINE,
            [["id", "in", prepared.plan["ids"]]],
            ["move_name", "amount_residual", "reconciled"],
        )

    async def apply(self, prepared: Prepared) -> int:
        plan, company = prepared.plan, prepared.company

        async def is_done() -> bool:
            now = [
                str(company.money(row["amount_residual"])) for row in await self._items(prepared)
            ]
            return bool(now != plan["open"])

        await self.change(lambda: self.write(company, LINE, "reconcile", plan["ids"]), is_done)
        return int(plan["ids"][0])

    async def read_back(self, prepared: Prepared, record_id: int) -> OperationResult:
        rows = await self._items(prepared)
        left = [row for row in rows if not row["reconciled"]]
        return OperationResult(
            record_id=record_id,
            reference=", ".join(row["move_name"] for row in rows),
            status="partially reconciled" if left else "reconciled",
            facts=facts(
                *(
                    (
                        f"Still open on {row['move_name']} ({prepared.company.currency})",
                        prepared.company.money(row["amount_residual"]),
                    )
                    for row in left
                )
            ),
        )
